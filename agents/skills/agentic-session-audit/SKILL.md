---
name: agentic-session-audit
description: Deterministically audit OpenCode/T3 Code session history for token usage, context growth, repeated tool calls, agent/model cost, and SSA CLI usage. Use when asked to analyse agent sessions, token spend, repeated workflows, provider fallback, or to re-run the periodic agentic-usage audit. Reads opencode.db read-only and produces metrics, CSVs, a summary and a baseline comparison.
---

# Agentic session audit

Produce the same numbers every time from the OpenCode SQLite database. The script does the measurement; you write the narrative.

## When to use

- The user asks where token usage went, which agents/models cost most, or what work was repeated.
- A periodic recheck is due (baseline: 2026-10-15 → 2026-11-30, see `references/baseline-2026-11-30.json`).
- The user asks about `ssa` CLI usage, failure rates, discovery calls or long operations.

Do not use it to review code, diagnose a specific session, or read one conversation. Use `session.context`/SQL for that.

## Data

- Primary source: `~/.local/share/opencode/opencode.db` (SQLite, read-only).
- T3 stores no second copy of messages; Codex and Claude histories are separate and usually out of scope.
- Window is **half-open**: `start <= message.time_created < end`. Pass a datetime for a precise cutoff, e.g. `--end 2026-11-30T21:30:00`.
- Include root and child sessions; `parent_id` distinguishes them. Category is assigned on the root and inherited by children.

## Quick start

```bash
SKILL=~/.agents/skills/agentic-session-audit

# Full audit
python3 "$SKILL/scripts/audit.py" \
  --start 2026-10-15 --end 2026-12-01 \
  --overrides "$SKILL/references/overrides.json" \
  --out ./audit-2026-12

# Recheck against the baseline
python3 "$SKILL/scripts/audit.py" \
  --start 2026-12-01 --end 2027-01-01 \
  --overrides "$SKILL/references/overrides.json" \
  --baseline "$SKILL/references/baseline-2026-11-30.json" \
  --out ./recheck-2027-01
```

Outputs in `--out`:

| File | Contents |
|---|---|
| `metrics.json` | every computed metric; the source of truth |
| `summary.md` | deterministic tables: scope, concentration, categories, agents, tools, shell, repetition, SSA, top sessions |
| `sessions.csv` | one row per session, sorted by tokens |
| `ssa_commands.csv` | one row per `ssa` invocation, sanitised and truncated |
| `comparison.md` | only with `--baseline`; baseline/current/delta |

Charts are optional:

```bash
python3 "$SKILL/scripts/charts.py" --metrics ./audit-2026-12/metrics.json --out ./audit-2026-12/charts
```

`charts.py` needs matplotlib. If it is missing, use a venv (`python3 -m venv .venv && .venv/bin/pip install matplotlib`) or skip charts.

## How to write the report

Keep the structure of the 2026-11 audit:

1. **Scope and coverage** — sessions, roots/children, turns, tools, window, exclusions.
2. **Where tokens went** — total, cache/output ratio, concentration, category/agent/model tables, top sessions.
3. **Context** — median/p90/max, share above 256 k, compaction count from the DB if relevant.
4. **Repeated work** — shell purpose, `cd`/`workdir`, build/test failure rate, repeat reads, subagents, questions, skills.
5. **SSA** — calls, failure rate, discovery share, `--json` share, long operations, top failing commands.
6. **Recommendations** — only what the numbers support; name the evidence and the acceptance metric.

Use `summary.md` for the tables. Do not recompute numbers by hand; quote `metrics.json`.

## Recheck decision rules

Compare against `references/baseline-2026-11-30.json`:

| Metric | Baseline | Target |
|---|---:|---:|
| Median context | 92 k | < 120 k |
| Turns > 256 k context | 21.2% | < 10% |
| Orchestrator share | 78.2% | < 50% |
| Top-2 concentration | 35.9% | < 20% |
| Repeat reads (extra) | 4,802 | < 5 per session |
| Shell calls with `cd` | 43.7% | < 10% |
| Shell calls with `workdir` | 22.1% | > 80% |
| Build/test failure rate | 28.4% | < 15% |
| SSA discovery share | 24.5% | < 5% after `surface` |

If context misses the target, the prompt budget is not being obeyed; propose a declarative model `limit.context` ≈ 250 k, not more prompt text. If `cd` stays high while `workdir` stays low, the model is ignoring the tool schema; that is an upstream shell fix, not a prompt fix.

## Metric semantics

- **Token volume** = `tokens.input + tokens.cache.read` per assistant message. This is attendance, not billing.
- **Context per turn** = the same value for one message. Median/p90/max are over in-window assistant turns.
- **Reported cost** = `data.cost`. Flat-rate/free providers report 0.
- **Concentration** = top-N sessions' share of total token volume.
- **Orchestrator share** = per-message `agent = orchestrator` tokens / total. It is not the same as the session owner.
- **Repeat reads** = `read` calls on a `(session, path)` already read in that session; `context_tax_estimate` is an upper bound (chars/4 × later turns, ignoring compaction).
- **Build/test** = shell commands whose first meaningful segment is test/tsc/build/lint/verify.
- **SSA discovery** = `-h/--help`, bare `ssa`, or `--version`.
- **Failure** = tool status `error` or non-zero `metadata.exit`. Chained commands can mis-attribute; say so when a failure looks impossible.

## Caveats to state in the report

- Cache-read volume is provider-reported; compare within the dataset, not against a bill.
- Cost is understated for flat-rate/free models.
- Context-tax figures are upper bounds; compaction and provider truncation are ignored.
- Tool output is capped near 51 KB; byte totals are lower bounds.
- Category assignment is heuristic plus `references/overrides.json` for known large sessions. Review `other` (usually < 1% of tokens) before drawing conclusions.
- One detached shell call can report an absurd duration (tens of hours); exclude it from time totals or call it out.
- A skill that did not exist during the window cannot be judged by zero usage.

## Updating overrides

`references/overrides.json` maps `session_id -> category` for sessions whose title is ambiguous. Add entries only after inspecting the session's first prompt and tools. Never delete an entry without a replacement; it keeps category totals comparable across audits.

## Determinism rules

- Fix the window in the command and quote it in the report.
- Use the same `--overrides` file for every comparison.
- Do not edit `metrics.json` by hand; regenerate it.
- The database grows; a missing end date means the numbers move. Always pass `--end`.

## Safety

The script opens the DB with `mode=ro` and never writes to it. `ssa_commands.csv` redacts `PASS=`, `PASSWORD`, `TOKEN`, `SECRET` and `Authorization` and truncates commands to 500 chars. Do not paste credentials, full logs or raw transcripts into the report.

See `references/schema.md` for storage details and `references/metrics.md` for definitions and the baseline values.
