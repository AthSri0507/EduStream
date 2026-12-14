"""Figures for the agent report: the agent structure diagram and four result charts (from metrics.json).

    .venv\\Scripts\\python analysis\\agent_report\\figures.py      -> analysis/agent_report/fig_*.png
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

HERE = Path(__file__).resolve().parent
M = json.loads((HERE / "metrics.json").read_text(encoding="utf-8"))

for f in ("calibri.ttf", "calibrib.ttf"):
    p = Path("C:/Windows/Fonts") / f
    if p.exists():
        font_manager.fontManager.addfont(str(p))
plt.rcParams.update({"font.family": "Calibri", "font.size": 10, "axes.edgecolor": "#BBBBBB",
                     "axes.labelcolor": "#191919", "xtick.color": "#666666", "ytick.color": "#666666",
                     "text.color": "#191919", "axes.spines.top": False, "axes.spines.right": False})

S1, S2, S3 = "#257de0", "#f47230", "#00b894"      # validated categorical slots 1-3 (light surface)
INK, MUTED, GRID = "#191919", "#666666", "#E6E6E6"
AGENT_FILL, AGENT_EDGE = "#E3EEFB", S1
PLAIN_FILL, PLAIN_EDGE = "#F3F3F3", "#9A9A9A"
BUS_FILL = "#FFF4EC"


# ------------------------------------------------------------------------------------------- diagram
def box(ax, x, y, w, h, title, sub="", agent=False, edge=None, fill=None, bold=True):
    fc = fill or (AGENT_FILL if agent else PLAIN_FILL)
    ec = edge or (AGENT_EDGE if agent else PLAIN_EDGE)
    ax.add_patch(FancyBboxPatch((x - w / 2, y - h / 2), w, h, boxstyle="round,pad=0.02,rounding_size=0.12",
                                fc=fc, ec=ec, lw=1.6 if agent else 1.0))
    ax.text(x, y + (0.17 if sub else 0), title, ha="center", va="center", fontsize=10.5,
            weight="bold" if bold else "normal", color=INK)
    if sub:
        ax.text(x, y - 0.22, sub, ha="center", va="center", fontsize=8.6, color=MUTED, linespacing=1.15)


def arrow(ax, a, b, label="", dashed=False, color="#555555", rad=0.0, lpos=0.5, loff=(0, 0.13), fs=8.2):
    ax.add_patch(FancyArrowPatch(a, b, arrowstyle="-|>", mutation_scale=11, lw=1.1, color=color,
                                 linestyle=(0, (4, 3)) if dashed else "solid",
                                 connectionstyle=f"arc3,rad={rad}", shrinkA=2, shrinkB=2))
    if label:
        x = a[0] + (b[0] - a[0]) * lpos + loff[0]
        y = a[1] + (b[1] - a[1]) * lpos + loff[1]
        ax.text(x, y, label, ha="center", va="center", fontsize=fs, color=MUTED,
                bbox=dict(fc="white", ec="none", pad=0.6))


def diagram() -> None:
    fig, ax = plt.subplots(figsize=(14, 8.6))
    ax.set_xlim(0, 17)
    ax.set_ylim(0.1, 10.95)
    ax.axis("off")

    # the event bus: Kafka topics
    ax.add_patch(FancyBboxPatch((0.3, 4.4), 16.4, 1.2, boxstyle="round,pad=0.02,rounding_size=0.15",
                                fc=BUS_FILL, ec=S2, lw=1.3))
    ax.text(1.12, 5.18, "Kafka event log", ha="center", va="center", fontsize=10.5, weight="bold")
    ax.text(1.12, 4.8, "shared blackboard\nand durable memory", ha="center", va="center", fontsize=8.2,
            color=MUTED, linespacing=1.1)
    topics = {"video_audio": 2.9, "board_frames": 4.7, "transcriptions": 6.5, "window_summaries": 8.3,
              "board_text": 10.1, "final_notes": 11.9, "alerts, dlq": 13.7}
    for name, x in topics.items():
        ax.add_patch(FancyBboxPatch((x - 0.85, 4.7), 1.7, 0.6, boxstyle="round,pad=0.01,rounding_size=0.08",
                                    fc="white", ec="#D8A27F", lw=0.9))
        ax.text(x, 5.0, name, ha="center", va="center", fontsize=8.4, family="Consolas", color=INK)
    TOP, BOT = 5.32, 4.68

    # above the bus: perception, notes, critic, router
    box(ax, 2.9, 8.0, 2.2, 1.0, "Lecture audio", "recording or live\nloopback, 10 s chunks")
    box(ax, 5.6, 8.0, 2.3, 1.0, "A1 Transcription", "Whisper base.en x3\nsimple reflex", agent=True)
    box(ax, 7.4, 6.6, 2.1, 0.85, "Kafka Streams", "30 s event-time windows")
    box(ax, 10.0, 8.0, 2.5, 1.0, "A2 Note Agent", "drafts every 90 s\ngoal-based", agent=True)
    box(ax, 13.2, 8.0, 2.5, 1.0, "A3 Consolidation", "topics every ~6 min\ngoal-based, reflective", agent=True)
    box(ax, 11.6, 9.75, 3.0, 0.9, "A4 Verifier (critic)", "labels every statement\nmodel-based reflex",
        agent=True)
    box(ax, 15.7, 9.0, 1.9, 1.0, "LLM router", "token budget, model\nchain; utility-based", edge=S2, fill=BUS_FILL)

    arrow(ax, (2.9, 7.5), (2.9, TOP))
    arrow(ax, (3.3, TOP), (5.2, 7.5), "consumes", lpos=0.5, loff=(-0.45, 0))
    arrow(ax, (6.0, 7.5), (6.5, TOP), "publishes", lpos=0.62, loff=(-0.5, 0))
    arrow(ax, (6.75, TOP), (7.1, 6.18))
    arrow(ax, (7.7, 6.18), (8.15, TOP))
    arrow(ax, (8.55, TOP), (9.35, 7.5), "windows", lpos=0.3, loff=(0.45, 0))
    arrow(ax, (10.0, TOP), (10.05, 7.5), "board lines", lpos=0.45, loff=(0.0, 0))
    arrow(ax, (10.9, 7.5), (11.75, TOP), "notes.v3", lpos=0.38, loff=(0.45, 0))
    arrow(ax, (12.9, 7.5), (12.1, TOP), "consolidation.v1", lpos=0.4, loff=(0.75, 0))
    arrow(ax, (11.25, 8.0), (11.95, 8.0))
    ax.text(11.6, 7.78, "drafts", ha="center", fontsize=8.2, color=MUTED)
    for a, b in (((10.4, 8.5), (11.0, 9.3)), ((12.8, 8.5), (12.2, 9.3))):
        ax.add_patch(FancyArrowPatch(a, b, arrowstyle="<|-|>", mutation_scale=11, lw=1.2, color=S1))
    ax.text(11.6, 8.9, "statements /\nverdicts", ha="center", fontsize=8.2, color=MUTED, linespacing=1.05)
    arrow(ax, (14.75, 8.75), (14.45, 8.35), dashed=True, color=S2)
    arrow(ax, (14.75, 9.35), (13.05, 9.6), dashed=True, color=S2)
    ax.plot([15.7, 15.7, 9.3, 9.3], [9.5, 10.7, 10.7, 8.75], color=S2, ls=(0, (4, 3)), lw=1.1)
    arrow(ax, (9.3, 8.8), (9.3, 8.52), color=S2)
    arrow(ax, (15.7, 8.5), (14.75, 2.7), dashed=True, color=S2)

    # below the bus: board, storage, assistant, student
    box(ax, 2.9, 2.2, 2.2, 1.0, "Shared screen", "meeting window or\nvideo, sampled every 2 s")
    box(ax, 6.4, 2.2, 2.6, 1.0, "A6 Board reader", "local vision model (Ollama)\nutility-based", agent=True)
    box(ax, 9.0, 2.2, 2.0, 0.9, "DB sink", "only writer")
    box(ax, 11.4, 2.2, 2.0, 0.9, "SQLite", "long-term memory\nFTS5 + embeddings")
    box(ax, 13.9, 2.2, 2.4, 1.0, "A5 Lecture Assistant", "plan, tools, answer, verify\ngoal-based", agent=True)
    box(ax, 16.1, 2.2, 1.3, 0.8, "Dashboard", "")
    box(ax, 16.1, 0.65, 1.3, 0.6, "Student", "", fill="white")

    arrow(ax, (3.3, 2.7), (4.5, BOT), "keyframe refs", lpos=0.5, loff=(-0.65, 0))
    arrow(ax, (4.95, BOT), (5.85, 2.7), "consumes", lpos=0.5, loff=(0.55, 0))
    arrow(ax, (7.3, 2.7), (9.95, BOT), "board.v1 text", lpos=0.3, loff=(-0.25, 0.25))
    arrow(ax, (9.0, 4.4), (9.0, 2.65), "all topics", lpos=0.62, loff=(0.0, 0), color="#7A7A7A")
    arrow(ax, (10.0, 2.2), (10.4, 2.2))
    ax.add_patch(FancyArrowPatch((12.4, 2.2), (12.7, 2.2), arrowstyle="<|-|>", mutation_scale=10, lw=1.1,
                                 color="#555555"))
    ax.text(12.55, 2.78, "tools", ha="center", fontsize=8.2, color=MUTED)
    arrow(ax, (11.4, 1.75), (15.45, 1.95), color="#7A7A7A", rad=0.28)
    ax.text(13.5, 1.12, "read-only queries", ha="center", fontsize=8.2, color=MUTED,
            bbox=dict(fc="white", ec="none", pad=0.6))
    arrow(ax, (15.1, 2.35), (15.45, 2.35))
    ax.add_patch(FancyArrowPatch((16.1, 0.95), (16.1, 1.8), arrowstyle="<|-|>", mutation_scale=10, lw=1.1,
                                 color=INK))

    # legend
    lx, ly = 0.45, 0.35
    for i, (fc, ec, txt) in enumerate(((AGENT_FILL, AGENT_EDGE, "Agent evaluated in this report (A1-A6)"),
                                       (BUS_FILL, S2, "Shared utility component"),
                                       (PLAIN_FILL, PLAIN_EDGE, "Non-agent component"))):
        ax.add_patch(FancyBboxPatch((lx + i * 3.9, ly), 0.45, 0.3, boxstyle="round,pad=0.01,rounding_size=0.05",
                                    fc=fc, ec=ec))
        ax.text(lx + i * 3.9 + 0.6, ly + 0.15, txt, va="center", fontsize=8.8)
    ax.plot([12.0, 12.5], [0.5, 0.5], color=S2, ls=(0, (4, 3)), lw=1.1)
    ax.text(12.6, 0.5, "LLM calls via the router", va="center", fontsize=8.8)
    fig.savefig(HERE / "fig_agents.png", dpi=220, bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ------------------------------------------------------------------------------------------- charts
def half_up(v, nd=1):
    from decimal import ROUND_HALF_UP, Decimal
    return float(Decimal(str(v)).quantize(Decimal(1).scaleb(-nd), rounding=ROUND_HALF_UP))


def grouped(ax, groups, series, fmt="{:.1f}", unit=""):
    n = len(series)
    width = 0.78 / n
    for i, (name, color, values) in enumerate(series):
        xs = [g + (i - (n - 1) / 2) * width for g in range(len(groups))]
        bars = ax.bar(xs, values, width * 0.92, color=color, label=name, zorder=3)
        for b, v in zip(bars, values):
            ax.text(b.get_x() + b.get_width() / 2, b.get_height(), fmt.format(v) + unit, ha="center",
                    va="bottom", fontsize=9, color=INK)
    ax.set_xticks(range(len(groups)), groups)
    ax.yaxis.grid(True, color=GRID, zorder=0)
    ax.tick_params(length=0)
    ax.legend(frameon=False, fontsize=9, loc="upper right")


def chart_faithfulness() -> None:
    na, co = M["note_agent"]["frozen_live_series"], M["consolidation"]["frozen_live_series"]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    grouped(ax, ["A2 Note Agent (drafts)", "A3 Consolidation (topics)"],
            [("Proposed by the agent", S1, [na["unsupported_proposed_pct"], co["unsupported_proposed_pct"]]),
             ("Stored after verification", S2, [na["unsupported_stored_pct"], co["unsupported_stored_pct"]])],
            unit=" %")
    ax.axhline(5, color=MUTED, lw=0.9, ls=(0, (3, 3)), zorder=2)
    ax.text(1.42, 5.25, "target 5 %", fontsize=8.5, color=MUTED, ha="right")
    ax.set_ylabel("Unsupported statements (%)")
    ax.set_ylim(0, 12)
    fig.savefig(HERE / "fig_faithfulness.png", dpi=220, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def chart_verifier() -> None:
    r = M["verifier"]["rules"]
    names = [("LLM verifier alone", S1, r["Verifier alone (gpt-oss-20b)"]),
             ("Full check as deployed", S2, r["Full check as deployed"]),
             ("Lexical rule (baseline)", S3, r["Lexical rule instead of verifier (baseline)"])]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    grouped(ax, ["Precision", "Recall", "F1"],
            [(n, c, [v["precision"], v["recall"], v["f1"]]) for n, c, v in names], fmt="{:.2f}")
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("Score (UNSUPPORTED class)")
    ax.legend(frameon=False, fontsize=8.6, loc="upper left")
    fig.savefig(HERE / "fig_verifier.png", dpi=220, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def chart_wer() -> None:
    w = M["transcription"]["wer"]
    d, r = w["default decoding"], w["deployed: re-decode with repetition penalty"]
    keys = ["ocw6001_l01", "ocw6001_l02", "ocw6006_l01", "ocw6006_l02"]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    grouped(ax, ["L2", "L3", "L4", "L5", "Pooled"],
            [("Default decoding", S1, [half_up(round(d["per_lecture"][k] * 100, 4)) for k in keys]
              + [half_up(round(d["wer"] * 100, 4))]),
             ("Deployed retry", S2, [half_up(round(r["per_lecture"][k] * 100, 4)) for k in keys]
              + [half_up(round(r["wer"] * 100, 4))])], unit=" %")
    ax.axhline(15, color=MUTED, lw=0.9, ls=(0, (3, 3)), zorder=2)
    ax.text(1.0, 15.6, "target 15 %", fontsize=8.5, color=MUTED, ha="center")
    ax.set_ylabel("Word error rate (%)")
    ax.set_ylim(0, 30)
    fig.savefig(HERE / "fig_wer.png", dpi=220, bbox_inches="tight", facecolor="white")
    plt.close(fig)


def chart_board() -> None:
    m = M["board_reader"]["r3"]["readers"]
    q, g = m["qwen3-vl:4b"]["heldout"], m["qwen2.5vl:3b"]["heldout"]
    fig, ax = plt.subplots(figsize=(6.4, 3.0))
    grouped(ax, ["Number recall", "Word recall"],
            [("qwen3-vl:4b (deployed)", S1, [q["recall"] * 100, q["words"] * 100]),
             ("qwen2.5vl:3b (before)", S2, [g["recall"] * 100, g["words"] * 100])], fmt="{:.0f}", unit=" %")
    ax.axhline(90, color=MUTED, lw=0.9, ls=(0, (3, 3)), zorder=2)
    ax.text(0.5, 91.5, "target 90 %", fontsize=8.5, color=MUTED, ha="center")
    ax.set_ylim(0, 118)
    ax.set_yticks([0, 20, 40, 60, 80, 100])
    ax.set_ylabel("Recall against the reference (%)")
    ax.legend(frameon=False, fontsize=8.6, loc="upper left", ncol=2)
    fig.savefig(HERE / "fig_board.png", dpi=220, bbox_inches="tight", facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    diagram()
    chart_faithfulness()
    chart_verifier()
    chart_wer()
    chart_board()
    print("figures written")
