#!/usr/bin/env python3
"""Optional charts for the agentic session audit. Requires matplotlib."""
import argparse
import collections
import datetime as dt
import json
import os

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
except ImportError:
    raise SystemExit("matplotlib is not installed. Use a venv: python3 -m venv .venv && .venv/bin/pip install matplotlib")

PAL = ["#33658a", "#86bbd8", "#f6ae2d", "#f26419", "#55dde0", "#2f4858", "#9b8ec4", "#7fb069"]
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "axes.titlesize": 12, "axes.titleweight": "bold",
    "axes.edgecolor": "#888", "axes.linewidth": 0.8, "figure.facecolor": "white", "savefig.bbox": "tight",
})


def clean(ax, ygrid=True):
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    if ygrid:
        ax.grid(axis="y", color="#e6e6e6", linewidth=0.8)
        ax.set_axisbelow(True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--metrics", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    m = json.load(open(args.metrics))
    os.makedirs(args.out, exist_ok=True)

    daily = m.get("daily", {})
    dates = sorted(daily)
    if dates:
        weekly = collections.OrderedDict()
        for d in dates:
            y, w, _ = dt.date.fromisoformat(d).isocalendar()
            k = f"{y}-W{w:02d}"
            a = weekly.setdefault(k, [0, 0, 0])
            a[0] += daily[d]["tokens"]
            a[1] += daily[d]["turns"]
            a[2] += daily[d]["tools"]
        keys = list(weekly)
        x = np.arange(len(keys))
        fig, (ax, ax2) = plt.subplots(1, 2, figsize=(13, 4.6))
        ax.bar(x, [weekly[k][0] / 1e9 for k in keys], color=PAL[0])
        ax.set_xticks(x)
        ax.set_xticklabels([k[5:] if len(k) > 5 else k for k in keys])
        ax.set_ylabel("tokens (billions)")
        ax.set_title("Token volume per week")
        clean(ax)
        ax2.bar(x - 0.2, [weekly[k][1] for k in keys], width=0.4, color=PAL[1], label="turns")
        ax2.bar(x + 0.2, [weekly[k][2] for k in keys], width=0.4, color=PAL[3], label="tool calls")
        ax2.set_xticks(x)
        ax2.set_xticklabels([k[5:] if len(k) > 5 else k for k in keys])
        ax2.set_title("Activity per week")
        ax2.legend(frameon=False, fontsize=9)
        clean(ax2)
        fig.savefig(os.path.join(args.out, "weekly-volume.png"), dpi=170)
        plt.close(fig)

    top = m.get("top_sessions", [])[:15]
    if top:
        cats = sorted({r["category"] for r in top})
        cmap = {c: PAL[i % len(PAL)] for i, c in enumerate(cats)}
        labels = [r["title"][:44] for r in top][::-1]
        vals = [r["total"] / 1e9 for r in top][::-1]
        cols = [cmap[r["category"]] for r in top][::-1]
        fig, ax = plt.subplots(figsize=(11, 6))
        bars = ax.barh(labels, vals, color=cols)
        for b, v in zip(bars, vals):
            ax.text(v + max(vals) * 0.01, b.get_y() + b.get_height() / 2, f"{v:.2f}B", va="center", fontsize=8)
        ax.set_xlabel("tokens (billions, input + cache read)")
        ax.set_title("Top sessions by token volume")
        clean(ax, ygrid=False)
        ax.grid(axis="x", color="#e6e6e6")
        ax.set_axisbelow(True)
        handles = [plt.Rectangle((0, 0), 1, 1, color=cmap[c]) for c in cats]
        ax.legend(handles, cats, frameon=False, fontsize=8, title="category", loc="lower right")
        fig.savefig(os.path.join(args.out, "top-sessions.png"), dpi=170)
        plt.close(fig)

    cat = sorted(m.get("by_category", {}).items(), key=lambda kv: -kv[1]["tokens"])
    ag = sorted(m.get("by_agent_message", {}).items(), key=lambda kv: -kv[1]["tokens"])
    if cat or ag:
        fig, axes = plt.subplots(1, 2, figsize=(13, 4.8))
        if cat:
            axes[0].barh([k for k, _ in cat][::-1], [v["tokens"] / 1e9 for _, v in cat][::-1], color=PAL[0])
            axes[0].set_title("Tokens by category")
            axes[0].set_xlabel("billions")
            clean(axes[0], ygrid=False)
            axes[0].grid(axis="x", color="#e6e6e6")
            axes[0].set_axisbelow(True)
        if ag:
            axes[1].barh([k for k, _ in ag][::-1], [v["tokens"] / 1e9 for _, v in ag][::-1], color=PAL[1])
            axes[1].set_title("Tokens by agent (per message)")
            axes[1].set_xlabel("billions")
            clean(axes[1], ygrid=False)
            axes[1].grid(axis="x", color="#e6e6e6")
            axes[1].set_axisbelow(True)
        fig.savefig(os.path.join(args.out, "category-agent.png"), dpi=170)
        plt.close(fig)

    groups = list(m.get("ssa", {}).get("groups", {}).items())[:9]
    if groups:
        fig, (ax, ax2) = plt.subplots(1, 2, figsize=(13, 4.6))
        ax.barh([k for k, _ in groups][::-1], [v["n"] for _, v in groups][::-1], color=PAL[0])
        ax.set_title("SSA calls by group")
        ax.set_xlabel("calls")
        clean(ax, ygrid=False)
        ax.grid(axis="x", color="#e6e6e6")
        ax.set_axisbelow(True)
        ax2.barh([k for k, _ in groups][::-1], [v["failure_rate"] * 100 for _, v in groups][::-1], color=PAL[3])
        ax2.set_title("SSA failure rate by group")
        ax2.set_xlabel("% invocations failing")
        clean(ax2, ygrid=False)
        ax2.grid(axis="x", color="#e6e6e6")
        ax2.set_axisbelow(True)
        fig.savefig(os.path.join(args.out, "ssa-groups.png"), dpi=170)
        plt.close(fig)

    print(f"wrote charts to {args.out}")


if __name__ == "__main__":
    main()
