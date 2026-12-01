#!/usr/bin/env python3
"""Deterministic audit of OpenCode/T3 sessions.

Read-only. Produces metrics.json, summary.md, sessions.csv and ssa_commands.csv
for a date window, and optionally compares against a baseline metrics.json.

Usage:
  python3 audit.py --start 2026-10-15 --end 2026-12-01 --out ./audit-out
  python3 audit.py --start 2026-12-01 --end 2027-01-01 --baseline baseline.json --out ./recheck
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict

DEFAULT_DB = os.path.expanduser("~/.local/share/opencode/opencode.db")


# --------------------------------------------------------------------------- time

def epoch(value: str, end: bool = False) -> int:
    """Parse YYYY-MM-DD or ISO datetime in local time. The end is exclusive."""
    d = dt.datetime.fromisoformat(value)
    return int(d.timestamp() * 1000)


def iso(ms_value: int | None) -> str | None:
    if not ms_value:
        return None
    return dt.datetime.fromtimestamp(ms_value / 1000).isoformat(timespec="seconds")


def day(ms_value: int) -> str:
    return dt.datetime.fromtimestamp(ms_value / 1000).strftime("%Y-%m-%d")


def week(ms_value: int) -> str:
    y, w, _ = dt.datetime.fromtimestamp(ms_value / 1000).isocalendar()
    return f"{y}-W{w:02d}"


def pct(values, p):
    if not values:
        return 0
    values = sorted(values)
    k = min(len(values) - 1, int(round((len(values) - 1) * p)))
    return values[k]


# --------------------------------------------------------------------------- load

def load_sessions(con, start: int, end: int):
    rows = con.execute(
        """
        SELECT id, parent_id, title, directory, agent, model, cost,
               tokens_input, tokens_output, tokens_reasoning,
               tokens_cache_read, tokens_cache_write,
               time_created, time_updated, time_archived
        FROM session_v2
        WHERE time_updated >= ? AND time_created < ?
        """,
        (start, end),
    ).fetchall()
    sessions = {}
    for r in rows:
        d = dict(r)
        model = None
        if d.get("model"):
            try:
                m = json.loads(d["model"])
                model = f"{m.get('providerID','?')}/{m.get('id','?')}"
                if m.get("variant"):
                    model += f"#{m['variant']}"
            except Exception:
                model = d["model"]
        d["model_str"] = model
        d["dir"] = os.path.basename(d["directory"].rstrip("/")) or d["directory"]
        sessions[d["id"]] = d

    def root_of(sid):
        seen = set()
        cur = sid
        while cur in sessions and sessions[cur]["parent_id"] in sessions:
            if cur in seen:
                break
            seen.add(cur)
            cur = sessions[cur]["parent_id"]
        return cur

    for sid, s in sessions.items():
        s["root_id"] = root_of(sid)
        s["is_child"] = bool(s["parent_id"])
    return sessions


def load_messages(con, start: int, end: int):
    rows = con.execute(
        """
        SELECT id, session_id, type, seq, time_created, data
        FROM session_message
        WHERE time_created >= ? AND time_created < ?
        ORDER BY session_id, seq
        """,
        (start, end),
    ).fetchall()
    messages = []
    for r in rows:
        try:
            j = json.loads(r["data"])
        except Exception:
            j = {}
        rec = {
            "id": r["id"],
            "session_id": r["session_id"],
            "type": r["type"],
            "seq": r["seq"],
            "ts": r["time_created"],
            "data": j,
        }
        if r["type"] == "assistant":
            tok = j.get("tokens") or {}
            cache = tok.get("cache") or {}
            rec.update(
                agent=j.get("agent"),
                provider=(j.get("model") or {}).get("providerID"),
                model=(j.get("model") or {}).get("id"),
                variant=(j.get("model") or {}).get("variant"),
                cost=j.get("cost") or 0.0,
                tin=tok.get("input") or 0,
                tout=tok.get("output") or 0,
                treason=tok.get("reasoning") or 0,
                tcr=cache.get("read") or 0,
                tcw=cache.get("write") or 0,
                finish=j.get("finish"),
                error=j.get("error") if not isinstance(j.get("error"), dict) else j["error"].get("name"),
                has_content=bool(j.get("content")),
            )
            rec["total"] = rec["tin"] + rec["tcr"]
        elif r["type"] in ("user", "synthetic"):
            rec["text"] = j.get("text") or ""
        else:
            rec["text"] = j.get("text") or ""
        messages.append(rec)
    return messages


def load_parts(con, start: int, end: int):
    rows = con.execute(
        """
        SELECT message_id, session_id, type, time_created, data
        FROM session_part
        WHERE time_created >= ? AND time_created < ?
        """,
        (start, end),
    ).fetchall()
    parts = []
    for r in rows:
        try:
            j = json.loads(r["data"])
        except Exception:
            continue
        parts.append(
            {
                "message_id": r["message_id"],
                "session_id": r["session_id"],
                "type": r["type"],
                "ts": r["time_created"],
                "data": j,
            }
        )
    return parts


# --------------------------------------------------------------------------- tools

def tool_record(session_id, message_id, ts, block, source):
    state = block.get("state") or {}
    t = block.get("time") or state.get("time") or {}
    inp = state.get("input")
    content = state.get("content") or []
    out_text = ""
    if isinstance(content, list):
        out_text = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
    meta = state.get("metadata") or {}
    cid = block.get("id") or block.get("call_id") or f"{message_id}:{block.get('name')}:{ts}"
    start = t.get("created")
    end = t.get("completed")
    rec = {
        "session_id": session_id,
        "message_id": message_id,
        "call_id": cid,
        "tool": block.get("name"),
        "status": state.get("status"),
        "ts": ts,
        "t_start": start,
        "t_end": end,
        "input": inp if isinstance(inp, dict) else {},
        "input_raw": json.dumps(inp)[:20000] if inp is not None else "",
        "out_len": len(out_text),
        "out_text": out_text[:4000],
        "error": state.get("error") if isinstance(state.get("error"), str) else None,
        "exit": meta.get("exit"),
        "truncated": meta.get("truncated"),
        "source": source,
    }
    if start and end:
        rec["dur_ms"] = max(0, end - start)
    elif t.get("ran") and end:
        rec["dur_ms"] = max(0, end - t["ran"])
    else:
        rec["dur_ms"] = 0
    rec["is_error"] = state.get("status") == "error" or rec["exit"] not in (None, 0)
    return rec


def collect_tools(messages, parts):
    tools = {}

    def add(rec):
        key = (rec["session_id"], rec["call_id"])
        if key in tools and tools[key]["source"] == "part":
            return
        tools[key] = rec

    for m in messages:
        if m["type"] != "assistant":
            continue
        for block in (m["data"].get("content") or []):
            if isinstance(block, dict) and block.get("type") == "tool":
                add(tool_record(m["session_id"], m["id"], m["ts"], block, "inline"))
    for p in parts:
        if p["type"] != "tool":
            continue
        block = p["data"]
        block.setdefault("id", block.get("call_id"))
        add(tool_record(p["session_id"], p["message_id"], p["ts"], block, "part"))
    return list(tools.values())


# --------------------------------------------------------------------------- categories

CATEGORY_RULES = [
    ("diagnosis", r"diagnos|root cause|investigat|why |failure|fails|failed|broken|not work|exception|npe|error|troubleshoot|stuck|hang|timeout|404|403|oom|malformed|conflict|missing"),
    ("review", r"\breview\b|technical review|verify review|contribution guideline|review comment|standards review"),
    ("research", r"\baudit\b|\bmap\b|mapping|estimate|impact|study|analysis|\bplan\b|design |check how|evaluate|cross-check|inventory"),
    ("env-ops", r"\bdeploy|redeploy|upgrade|install|helm|k8s|kubernetes|cluster|reconcile|autoscal|scaling|admission|webhook|network polic|environment|jenkins build|build times"),
    ("app-dev", r"\bimplement\b|\bjira\b|ics-?\d+|ics2-\d+|add |rework|migrat|support |fix "),
    ("dev-tooling", r"wifi|vpn|bluetooth|mouse|monitor|headset|audio|brightness|ghostty|apt |discord|tailscale|appimage|package availability|pair my phone|screen|keyboard|dock|outlook|computer use|mcp |opencode|t3 code|t3 server|dotfiles|fuzzel|stow|notification|resolution|laptop"),
]


def classify(sid, title, dirname, first_prompt, overrides):
    if sid in overrides:
        return overrides[sid]
    t = (title + " " + dirname).lower()
    if t.strip() in ("pinned",) or "generatethreadtitle" in t:
        return "meta"
    if any(k in t for k in ("smoke_ok", "luna_ok", "mai_ok", "haiu_ok", "session_wins", "asdf;lkj", "model identification", "arithmetic question", "exact reply")):
        return "meta"
    if "audit" in t and any(k in t for k in ("opencode", "agent", "use ai", "verification audit", "workflow")):
        return "meta"
    if dirname == "ics2-ssa-dev-tools":
        if "review" in t:
            return "review"
        if any(k in t for k in ("diagnos", "investigat", "stuck", "lock", "does not work", "why")):
            return "diagnosis"
        return "ssa-cli-dev"
    if dirname.startswith("dap-") or "dataiku" in t or "bitbucket" in t or "openldap" in t or "keycloak" in t:
        if "review" in t:
            return "review"
        if any(k in t for k in ("diagnos", "root cause", "failure", "breakage", "why")):
            return "diagnosis"
        return "platform-svc"
    for cat, pat in CATEGORY_RULES:
        if re.search(pat, t):
            return cat
    return "other"


# --------------------------------------------------------------------------- ssa

SPLIT = re.compile(r"&&|\|\||;|\n|(?<!\|)\|(?!\|)")
ENV = re.compile(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)*(?:sudo\s+|timeout\s+\S+\s+|exec\s+)?(.*)$", re.S)
CMD = re.compile(r"^(?P<pre>(?:\./)?(?:[\w./-]*/)?)ssa(?P<rest>(?:\s.*)?)$", re.S)
VALUE_FLAGS = {"-e", "--env", "-s", "--suffix", "--repo", "--limit", "--check", "--component", "-i", "-l",
               "--type", "--server", "--timeout", "--file", "-f", "-o", "--output", "--format"}
SECRET = re.compile(r"(PASS|PASSWORD|TOKEN|SECRET|Authorization)[^\s]*", re.I)


def sanitize(text):
    return SECRET.sub("<redacted>", text)[:500]


def parse_ssa(tools):
    records = []
    for t in tools:
        if t["tool"] not in ("shell", "bash") or not t.get("input"):
            continue
        cmd = t["input"].get("command")
        if not cmd:
            continue
        for seg in SPLIT.split(cmd):
            seg = seg.strip()
            if not seg:
                continue
            body = (ENV.match(seg).group(1) if ENV.match(seg) else seg).lstrip("(${ ").strip()
            m = CMD.match(body)
            form = "installed"
            if not m:
                sm = re.match(r"^(?:bun|npx)\s+(?:run\s+)?(?:src/index\.ts|dev)\b(.*)$", body, re.S)
                if not sm:
                    continue
                args = (sm.group(1) or "").strip()
                form = "source"
            else:
                if "/ssa" in m.group("pre"):
                    continue
                args = (m.group("rest") or "").strip()
            toks = args.split()
            path, flags = [], []
            i = 0
            while i < len(toks):
                tk = toks[i]
                if tk in ("2>&1", "2>/dev/null", ">/dev/null", "|", "||", "&"):
                    i += 1
                    continue
                if tk.startswith("-"):
                    flags.append(tk)
                    if tk in VALUE_FLAGS and i + 1 < len(toks):
                        i += 2
                        continue
                elif len(path) < 2:
                    path.append(tk)
                i += 1
            records.append(
                {
                    "ts": t["ts"],
                    "session_id": t["session_id"],
                    "form": form,
                    "raw": seg,
                    "args": sanitize(args),
                    "group": path[0] if path else "(none)",
                    "path": " ".join(path),
                    "flags": flags,
                    "is_help": any(f in ("-h", "--help") for f in flags) or not path,
                    "failed": bool(t["is_error"]),
                    "dur_ms": t.get("dur_ms") or 0,
                    "out_len": t.get("out_len") or 0,
                }
            )
    return records


# --------------------------------------------------------------------------- metrics

def compute(con, start, end, overrides_path=None):
    sessions = load_sessions(con, start, end)
    messages = load_messages(con, start, end)
    parts = load_parts(con, start, end)
    tools = collect_tools(messages, parts)

    overrides = {}
    if overrides_path and os.path.exists(overrides_path):
        overrides = json.load(open(overrides_path))

    msgs_by = defaultdict(list)
    for m in messages:
        msgs_by[m["session_id"]].append(m)
    tools_by = defaultdict(list)
    for t in tools:
        tools_by[t["session_id"]].append(t)
    first_prompt = {}
    for sid, ms in msgs_by.items():
        for m in ms:
            if m["type"] == "user":
                first_prompt[sid] = (m.get("text") or "")[:300]
                break

    rows = []
    for sid, s in sessions.items():
        ms = msgs_by.get(sid, [])
        asst = [m for m in ms if m["type"] == "assistant"]
        if not asst:
            continue
        tl = tools_by.get(sid, [])
        ctx = [m["total"] for m in asst]
        rows.append(
            {
                "id": sid,
                "root_id": s["root_id"],
                "is_child": s["is_child"],
                "title": s["title"],
                "dir": s["dir"],
                "category": classify(sid, s["title"], s["dir"], first_prompt.get(sid, ""), overrides),
                "agent": s["agent"] or "",
                "model": s["model_str"] or "",
                "tin": sum(m["tin"] for m in asst),
                "tcr": sum(m["tcr"] for m in asst),
                "tout": sum(m["tout"] for m in asst),
                "treason": sum(m["treason"] for m in asst),
                "tcw": sum(m["tcw"] for m in asst),
                "cost": sum(m["cost"] for m in asst),
                "n_asst": len(asst),
                "n_user": sum(1 for m in ms if m["type"] == "user"),
                "n_tool": len(tl),
                "ctx_median": pct(ctx, 0.5),
                "ctx_max": max(ctx),
                "first_ts": asst[0]["ts"],
                "last_ts": asst[-1]["ts"],
            }
        )
        rows[-1]["total"] = rows[-1]["tin"] + rows[-1]["tcr"]

    for r in rows:
        root = next((x for x in rows if x["id"] == r["root_id"]), None)
        if r["is_child"] and root:
            r["category"] = root["category"]

    total = sum(r["total"] for r in rows)
    asst = [m for m in messages if m["type"] == "assistant"]
    ctx_all = [m["total"] for m in asst]
    by_agent_msg = defaultdict(lambda: {"tokens": 0, "turns": 0, "ctx": [], "cost": 0.0, "out": 0})
    for m in asst:
        a = by_agent_msg[m["agent"] or "root"]
        a["tokens"] += m["total"]
        a["turns"] += 1
        a["ctx"].append(m["total"])
        a["cost"] += m["cost"]
        a["out"] += m["tout"]

    def group(key):
        g = defaultdict(lambda: {"tokens": 0, "sessions": 0, "turns": 0, "tools": 0, "cost": 0.0, "ctx": []})
        for r in rows:
            d = g[key(r)]
            d["tokens"] += r["total"]
            d["sessions"] += 1
            d["turns"] += r["n_asst"]
            d["tools"] += r["n_tool"]
            d["cost"] += r["cost"]
            d["ctx"].append(r["ctx_median"])
        return g

    by_category = group(lambda r: r["category"])
    by_agent_session = group(lambda r: r["agent"] or "root")
    by_dir = group(lambda r: r["dir"])
    by_model = defaultdict(lambda: {"tokens": 0, "turns": 0, "ctx": [], "cost": 0.0})
    for m in asst:
        k = f"{m['provider']}/{m['model']}" + (f"#{m['variant']}" if m.get("variant") else "")
        d = by_model[k]
        d["tokens"] += m["total"]
        d["turns"] += 1
        d["ctx"].append(m["total"])
        d["cost"] += m["cost"]

    daily = defaultdict(lambda: {"tokens": 0, "turns": 0, "tools": 0, "cost": 0.0, "sessions": set()})
    for m in asst:
        d = daily[day(m["ts"])]
        d["tokens"] += m["total"]
        d["turns"] += 1
        d["cost"] += m["cost"]
        d["sessions"].add(m["session_id"])
    for t in tools:
        daily[day(t["ts"])]["tools"] += 1

    srt = sorted(rows, key=lambda r: -r["total"])
    concentration = {str(n): (sum(r["total"] for r in srt[:n]) / total if total else 0) for n in (1, 2, 5, 10, 20, 50)}

    def tool_stats():
        g = defaultdict(lambda: {"n": 0, "errors": 0, "out": 0, "durs": []})
        for t in tools:
            d = g[t["tool"]]
            d["n"] += 1
            d["errors"] += int(bool(t["is_error"]))
            d["out"] += t["out_len"]
            d["durs"].append(t.get("dur_ms") or 0)
        return {
            k: {
                "n": v["n"],
                "errors": v["errors"],
                "error_rate": v["errors"] / v["n"] if v["n"] else 0,
                "out_chars": v["out"],
                "p50_ms": pct(v["durs"], 0.5),
                "p90_ms": pct(v["durs"], 0.9),
                "total_s": sum(v["durs"]) / 1000,
            }
            for k, v in sorted(g.items(), key=lambda kv: -kv[1]["n"])
        }

    SKIP = {"cd", "export", "set", "source", "for", "while", "if", "then", "fi", "done", "do", "unset", "ulimit", "trap", "alias", "pushd", "popd", "sudo", "timeout", "env", "exec"}

    def purpose(cmd):
        if not cmd:
            return "empty"
        for seg in re.split(r"&&|\|\||;|\n|\|", cmd):
            seg = re.sub(r"^(?:[A-Za-z_][A-Za-z0-9_]*=\S+\s+)+", "", seg.strip())
            if not seg:
                continue
            tk = seg.split()[0].split("/")[-1]
            if tk in ("timeout", "sudo", "exec", "env"):
                parts2 = seg.split()
                if len(parts2) > 1:
                    seg = " ".join(parts2[1:])
                    tk = seg.split()[0].split("/")[-1]
            if tk in SKIP or tk.startswith("-"):
                continue
            if re.search(r"python3?\s+(-\s*)?<<|python3?\s+<<", cmd):
                return "python-heredoc"
            if tk == "git":
                return "git"
            if tk in ("bun", "bunx", "npm", "npx", "mvn", "mvnw", "sh", "bash", "make", "vp"):
                return "build-test" if re.search(r"\b(test|tsc|build|check|lint|verify|biome|package)\b", seg) else "runtime"
            if tk in ("kubectl", "helm", "docker", "k3d", "aws", "ssh", "scp"):
                return "infra"
            if tk == "ssa":
                return "ssa"
            if tk in ("grep", "rg", "ag", "sed", "awk"):
                return "text-scan"
            if tk in ("cat", "head", "tail", "less", "bat"):
                return "file-view"
            if tk in ("ls", "find", "fd", "tree", "du", "stat", "file"):
                return "filesystem"
            if tk in ("jq", "yq"):
                return "json"
            if tk in ("curl", "wget"):
                return "http"
            return "other"
        return "other"

    shell = [t for t in tools if t["tool"] in ("shell", "bash") and t.get("input", {}).get("command")]
    shell_purpose = defaultdict(lambda: {"n": 0, "errors": 0, "out": 0, "durs": []})
    cd_prefixed = 0
    workdir = 0
    multi = 0
    for t in shell:
        cmd = t["input"]["command"]
        p = purpose(cmd)
        d = shell_purpose[p]
        d["n"] += 1
        d["errors"] += int(bool(t["is_error"]))
        d["out"] += t["out_len"]
        d["durs"].append(t.get("dur_ms") or 0)
        if re.match(r"^\s*cd\s", cmd):
            cd_prefixed += 1
        if t["input"].get("workdir"):
            workdir += 1
        if len(re.findall(r"&&|;|\|", cmd)) >= 2:
            multi += 1
    build = shell_purpose.get("build-test", {"n": 0, "errors": 0})

    # repeat reads + context tax (upper bound)
    turn_ts = defaultdict(list)
    for m in asst:
        turn_ts[m["session_id"]].append(m["ts"])
    for v in turn_ts.values():
        v.sort()
    import bisect
    reads = defaultdict(list)
    for t in tools:
        if t["tool"] == "read" and t["input"].get("path"):
            reads[(t["session_id"], t["input"]["path"])].append(t)
    extra_reads = 0
    read_tax = 0.0
    for (sid, path), v in reads.items():
        if len(v) > 1:
            extra_reads += len(v) - 1
            for t in v[1:]:
                after = len(turn_ts[sid]) - bisect.bisect_right(turn_ts[sid], t["ts"])
                read_tax += (t["out_len"] / 4.0) * after

    questions = [t for t in tools if t["tool"] == "question"]
    q_durs = [t.get("dur_ms") or 0 for t in questions]

    subs = [t for t in tools if t["tool"] == "subagent"]
    skills = [t for t in tools if t["tool"] == "skill"]

    ssa = parse_ssa(tools)
    ssa_groups = defaultdict(lambda: {"n": 0, "failed": 0, "dur": 0})
    for r in ssa:
        d = ssa_groups[r["group"]]
        d["n"] += 1
        d["failed"] += int(r["failed"])
        d["dur"] += r["dur_ms"]
    ssa_paths = Counter(r["path"] or "(help)" for r in ssa)
    ssa_help = sum(1 for r in ssa if r["is_help"])
    ssa_json = sum(1 for r in ssa if "--json" in r["flags"])
    ssa_fail = sum(1 for r in ssa if r["failed"])

    return {
        "window": {"start": iso(start), "end": iso(end), "start_ms": start, "end_ms": end},
        "scope": {
            "sessions": len(rows),
            "roots": sum(1 for r in rows if not r["is_child"]),
            "children": sum(1 for r in rows if r["is_child"]),
            "assistant_turns": len(asst),
            "user_messages": sum(1 for m in messages if m["type"] == "user"),
            "tool_calls": len(tools),
        },
        "tokens": {
            "input": sum(m["tin"] for m in asst),
            "cache_read": sum(m["tcr"] for m in asst),
            "cache_write": sum(m["tcw"] for m in asst),
            "output": sum(m["tout"] for m in asst),
            "reasoning": sum(m["treason"] for m in asst),
            "cost_usd": round(sum(m["cost"] for m in asst), 2),
            "total": total,
            "cache_ratio": (sum(m["tcr"] for m in asst) / sum(m["tout"] for m in asst)) if sum(m["tout"] for m in asst) else 0,
        },
        "context": {
            "median": pct(ctx_all, 0.5),
            "mean": sum(ctx_all) / len(ctx_all) if ctx_all else 0,
            "p90": pct(ctx_all, 0.9),
            "p99": pct(ctx_all, 0.99),
            "max": max(ctx_all) if ctx_all else 0,
            "share_gt_256k": sum(1 for x in ctx_all if x > 262144) / len(ctx_all) if ctx_all else 0,
        },
        "orchestrator_share": by_agent_msg.get("orchestrator", {}).get("tokens", 0) / total if total else 0,
        "concentration": concentration,
        "by_category": dict(by_category),
        "by_agent": dict(by_agent_session),
        "by_agent_message": {
            k: {"tokens": v["tokens"], "turns": v["turns"], "avg_ctx": v["tokens"] / v["turns"] if v["turns"] else 0, "cost": v["cost"], "output": v["out"]}
            for k, v in by_agent_msg.items()
        },
        "by_model": {k: {"tokens": v["tokens"], "turns": v["turns"], "avg_ctx": v["tokens"] / v["turns"] if v["turns"] else 0, "cost": v["cost"]} for k, v in by_model.items()},
        "by_dir": dict(by_dir),
        "daily": {k: {"tokens": v["tokens"], "turns": v["turns"], "tools": v["tools"], "sessions": len(v["sessions"]), "cost": v["cost"]} for k, v in sorted(daily.items())},
        "tools": tool_stats(),
        "shell": {
            "total": len(shell),
            "cd_prefixed": cd_prefixed,
            "cd_share": cd_prefixed / len(shell) if shell else 0,
            "workdir": workdir,
            "workdir_share": workdir / len(shell) if shell else 0,
            "multi_segment": multi,
            "multi_share": multi / len(shell) if shell else 0,
            "build_test": {"n": build["n"], "errors": build["errors"], "failure_rate": build["errors"] / build["n"] if build["n"] else 0},
            "purpose": {
                k: {"n": v["n"], "errors": v["errors"], "out_chars": v["out"], "total_s": sum(v["durs"]) / 1000, "p50_ms": pct(v["durs"], 0.5)}
                for k, v in sorted(shell_purpose.items(), key=lambda kv: -kv[1]["n"])
            },
        },
        "repeat_reads": {"extra": extra_reads, "distinct_pairs": len(reads), "paths_read_more_than_once": sum(1 for v in reads.values() if len(v) > 1), "context_tax_estimate": read_tax},
        "subagents": {
            "n": len(subs),
            "errors": sum(1 for t in subs if t["is_error"]),
            "parents": len(set(t["session_id"] for t in subs)),
            "by_agent": dict(Counter((t["input"].get("agent") if t.get("input") else None) for t in subs)),
            "per_1000_turns": (len(subs) / len(asst) * 1000) if asst else 0,
        },
        "questions": {
            "n": len(questions),
            "sessions": len(set(t["session_id"] for t in questions)),
            "wait_hours": round(sum(q_durs) / 3600000, 1),
            "median_wait_s": round(pct(q_durs, 0.5) / 1000, 1),
            "p90_wait_s": round(pct(q_durs, 0.9) / 1000, 1),
            "per_session": len(questions) / len(rows) if rows else 0,
        },
        "skills": dict(Counter((t["input"].get("id") or t["input"].get("name")) for t in skills)),
        "ssa": {
            "n": len(ssa),
            "sessions": len(set(r["session_id"] for r in ssa)),
            "time_h": round(sum(r["dur_ms"] for r in ssa) / 3600000, 2),
            "failed": ssa_fail,
            "failure_rate": ssa_fail / len(ssa) if ssa else 0,
            "help": ssa_help,
            "help_share": ssa_help / len(ssa) if ssa else 0,
            "json": ssa_json,
            "json_share": ssa_json / len(ssa) if ssa else 0,
            "groups": {k: {"n": v["n"], "failed": v["failed"], "failure_rate": v["failed"] / v["n"] if v["n"] else 0, "time_h": round(v["dur"] / 3600000, 2)} for k, v in sorted(ssa_groups.items(), key=lambda kv: -kv[1]["n"])},
            "paths": dict(ssa_paths.most_common(30)),
            "top_raw": dict(Counter(r["raw"].strip() for r in ssa).most_common(30)),
        },
        "top_sessions": [
            {k: r[k] for k in ("id", "title", "dir", "category", "agent", "model", "total", "tin", "tcr", "tout", "cost", "n_asst", "n_tool", "n_user", "ctx_median", "ctx_max")}
            for r in srt[:25]
        ],
        "rows": rows,
        "ssa_records": ssa,
    }


# --------------------------------------------------------------------------- outputs

def write_outputs(m, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    rows = m.pop("rows")
    ssa = m.pop("ssa_records")
    with open(os.path.join(out_dir, "metrics.json"), "w") as f:
        json.dump(m, f, indent=1)

    with open(os.path.join(out_dir, "sessions.csv"), "w", newline="") as f:
        cols = ["id", "root_id", "is_child", "title", "dir", "category", "agent", "model", "total",
                "tin", "tcr", "tout", "cost", "n_asst", "n_user", "n_tool", "ctx_median", "ctx_max"]
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in sorted(rows, key=lambda r: -r["total"]):
            w.writerow(r)

    with open(os.path.join(out_dir, "ssa_commands.csv"), "w", newline="") as f:
        cols = ["ts", "session_id", "form", "group", "path", "args", "failed", "dur_ms", "out_len", "is_help"]
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in sorted(ssa, key=lambda r: r["ts"]):
            rr = dict(r)
            rr["ts"] = iso(r["ts"])
            w.writerow(rr)

    with open(os.path.join(out_dir, "summary.md"), "w") as f:
        f.write(summary_markdown(m))


def summary_markdown(m):
    t = m["tokens"]
    s = m["scope"]
    c = m["context"]
    lines = []
    lines.append(f"# Session audit {m['window']['start']} → {m['window']['end']}\n")
    lines.append("## Scope\n")
    lines.append(f"- Sessions: **{s['sessions']}** ({s['roots']} root, {s['children']} child)")
    lines.append(f"- Assistant turns: **{s['assistant_turns']}**, user messages: {s['user_messages']}, tool calls: **{s['tool_calls']}**")
    lines.append(f"- Token volume: **{t['total']/1e9:.2f} B** (input {t['input']/1e6:.1f} M + cache read {t['cache_read']/1e9:.2f} B)")
    lines.append(f"- Output: {t['output']/1e6:.1f} M; cache read / output: {t['cache_ratio']:.0f}:1; cost: ${t['cost_usd']:.2f}")
    lines.append(f"- Context per turn: median {c['median']/1000:.0f} k, p90 {c['p90']/1000:.0f} k, max {c['max']/1000:.0f} k; >256 k: {c['share_gt_256k']*100:.1f}%")
    lines.append(f"- Orchestrator share: {m['orchestrator_share']*100:.1f}%")
    lines.append("")
    lines.append("## Concentration\n")
    for k in ("1", "2", "5", "10", "20", "50"):
        lines.append(f"- Top {k}: {m['concentration'][k]*100:.1f}%")
    lines.append("")
    lines.append("## Categories\n")
    lines.append("| Category | Tokens | Share | Sessions | Turns | Cost |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for k, v in sorted(m["by_category"].items(), key=lambda kv: -kv[1]["tokens"]):
        share = v["tokens"] / t["total"] * 100 if t["total"] else 0
        lines.append(f"| {k} | {v['tokens']/1e9:.2f} B | {share:.1f}% | {v['sessions']} | {v['turns']} | ${v['cost']:.0f} |")
    lines.append("")
    lines.append("## Agents (per message)\n")
    lines.append("| Agent | Tokens | Share | Turns | Avg context | Cost |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for k, v in sorted(m["by_agent_message"].items(), key=lambda kv: -kv[1]["tokens"]):
        share = v["tokens"] / t["total"] * 100 if t["total"] else 0
        lines.append(f"| {k} | {v['tokens']/1e9:.2f} B | {share:.1f}% | {v['turns']} | {v['avg_ctx']/1000:.0f} k | ${v['cost']:.0f} |")
    lines.append("")
    lines.append("## Tools\n")
    lines.append("| Tool | Calls | Errors | Error rate | Output | p50 |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for k, v in list(m["tools"].items())[:15]:
        lines.append(f"| {k} | {v['n']} | {v['errors']} | {v['error_rate']*100:.1f}% | {v['out_chars']/1e6:.1f} M | {v['p50_ms']:.0f} ms |")
    lines.append("")
    sh = m["shell"]
    lines.append("## Shell\n")
    lines.append(f"- calls: {sh['total']}; starts with `cd`: {sh['cd_share']*100:.1f}%; uses `workdir`: {sh['workdir_share']*100:.1f}%; multi-segment: {sh['multi_share']*100:.1f}%")
    lines.append(f"- build/test: {sh['build_test']['n']} calls, {sh['build_test']['errors']} failures ({sh['build_test']['failure_rate']*100:.1f}%)")
    lines.append("")
    lines.append("| Purpose | Calls | Errors | Output |")
    lines.append("|---|---:|---:|---:|")
    for k, v in list(sh["purpose"].items())[:12]:
        lines.append(f"| {k} | {v['n']} | {v['errors']} | {v['out_chars']/1e6:.1f} M |")
    lines.append("")
    lines.append("## Repetition\n")
    rr = m["repeat_reads"]
    lines.append(f"- repeat reads: {rr['extra']} extra across {rr['paths_read_more_than_once']} paths")
    lines.append(f"- subagents: {m['subagents']['n']} ({m['subagents']['per_1000_turns']:.1f} per 1,000 turns), {m['subagents']['errors']} errors")
    lines.append(f"- questions: {m['questions']['n']} in {m['questions']['sessions']} sessions, {m['questions']['wait_hours']} h wait")
    lines.append("")
    lines.append("## SSA\n")
    ss = m["ssa"]
    lines.append(f"- {ss['n']} calls in {ss['sessions']} sessions, {ss['time_h']} h; failures {ss['failure_rate']*100:.1f}%; help {ss['help_share']*100:.1f}%; `--json` {ss['json_share']*100:.1f}%")
    lines.append("")
    lines.append("| Group | Calls | Failure | Time |")
    lines.append("|---|---:|---:|---:|")
    for k, v in list(ss["groups"].items())[:10]:
        lines.append(f"| {k} | {v['n']} | {v['failure_rate']*100:.1f}% | {v['time_h']:.2f} h |")
    lines.append("")
    lines.append("## Top sessions\n")
    lines.append("| # | Session | Category | Tokens | Turns | Tools | Med ctx | Max ctx |")
    lines.append("|---|---|---|---:|---:|---:|---:|---:|")
    for i, r in enumerate(m["top_sessions"][:15], 1):
        lines.append(f"| {i} | {r['title'][:52]} | {r['category']} | {r['total']/1e9:.2f} B | {r['n_asst']} | {r['n_tool']} | {r['ctx_median']/1000:.0f} k | {r['ctx_max']/1000:.0f} k |")
    lines.append("")
    return "\n".join(lines)


def get_path(d, path):
    cur = d
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return None
    return cur


def compare(baseline_path, current):
    b = json.load(open(baseline_path))
    metrics = {
        "tokens.total": "token volume",
        "scope.assistant_turns": "assistant turns",
        "scope.sessions": "sessions",
        "context.median": "median context",
        "context.p90": "p90 context",
        "context.share_gt_256k": "share turns > 256k",
        "orchestrator_share": "orchestrator share",
        "concentration.2": "top-2 concentration",
        "shell.cd_share": "shell calls with cd",
        "shell.workdir_share": "shell calls with workdir",
        "shell.build_test.failure_rate": "build/test failure rate",
        "repeat_reads.extra": "repeat reads",
        "questions.per_session": "questions per session",
        "ssa.help_share": "SSA discovery share",
    }
    rows = []
    for path, label in metrics.items():
        bv = get_path(b, path)
        cv = get_path(current, path)
        if bv is None or cv is None:
            continue
        is_ratio = path in ("context.share_gt_256k",) or path.endswith("share") or "rate" in path or path.startswith("concentration")
        if is_ratio:
            bs, cs = f"{bv*100:.1f}%", f"{cv*100:.1f}%"
        elif path in ("context.median", "context.p90"):
            bs, cs = f"{bv/1000:.0f} k", f"{cv/1000:.0f} k"
        elif path == "tokens.total":
            bs, cs = f"{bv/1e9:.2f} B", f"{cv/1e9:.2f} B"
        elif path == "questions.per_session":
            bs, cs = f"{bv:.2f}", f"{cv:.2f}"
        else:
            bs, cs = f"{bv:,}", f"{cv:,}"
        delta = ""
        if isinstance(bv, (int, float)) and isinstance(cv, (int, float)) and bv:
            delta = f"{(cv - bv) / bv * 100:+.0f}%"
        rows.append((label, bs, cs, delta))
    return rows


def main():
    ap = argparse.ArgumentParser(description="Deterministic OpenCode session audit")
    ap.add_argument("--db", default=DEFAULT_DB)
    ap.add_argument("--start", required=True, help="ISO date, inclusive")
    ap.add_argument("--end", required=True, help="ISO date or datetime, exclusive")
    ap.add_argument("--out", default="./audit-out")
    ap.add_argument("--baseline", help="baseline metrics.json to compare against")
    ap.add_argument("--overrides", help="JSON map session_id -> category")
    args = ap.parse_args()

    start = epoch(args.start)
    end = epoch(args.end, end=True)
    if end <= start:
        sys.exit("end must be after start")

    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=60)
    con.row_factory = sqlite3.Row
    m = compute(con, start, end, args.overrides)
    write_outputs(m, args.out)

    if args.baseline:
        rows = compare(args.baseline, m)
        lines = ["# Recheck comparison\n", "| Metric | Baseline | Current | Delta |", "|---|---:|---:|---:|"]
        for label, bs, cs, delta in rows:
            lines.append(f"| {label} | {bs} | {cs} | {delta} |")
        with open(os.path.join(args.out, "comparison.md"), "w") as f:
            f.write("\n".join(lines) + "\n")
        print("\n".join(lines))

    print(f"wrote {args.out}/metrics.json, summary.md, sessions.csv, ssa_commands.csv", file=sys.stderr)


if __name__ == "__main__":
    main()
