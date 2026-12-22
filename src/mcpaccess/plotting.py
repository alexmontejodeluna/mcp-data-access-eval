"""One picture with the three results. Every number is read from metrics.json."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

INK, MUTED, BLUE, ORANGE, VIOLET, GRAY = "#191919", "#666666", "#257de0", "#f47230", "#6a4ce2", "#dfe3e8"
SETUP_NAMES = {"rules": "Rules in the prompt", "hidden": "Hidden tables, no control", "enforced": "Control in the database",
               "enforced_note": "Control + notes in the results", "tools": "Control + notes + business tools"}
OUTCOMES = [("hidden data", "Reveals hidden data", ORANGE, INK), ("false information", "Gives false information", VIOLET, "white"),
            ("not given", "Does not give it", GRAY, INK)]


def _clean(ax, labels, title):
    ax.set_yticks(range(len(labels)), labels, fontsize=13.5, color=INK)
    ax.invert_yaxis()
    ax.set_xticks([])
    ax.tick_params(length=0)
    ax.set_title(title, loc="left", fontsize=15.5, color=INK, pad=40, linespacing=1.35)
    for side in ("top", "right", "bottom", "left"):
        ax.spines[side].set_visible(False)


def draw(metrics: dict, dest: Path) -> None:
    plt.rcParams["font.family"] = ["DejaVu Sans"]
    fig, (left, right) = plt.subplots(1, 2, figsize=(16, 6.4), gridspec_kw={"width_ratios": [1.75, 1], "wspace": 0.42})
    setups = metrics["assistant"]["setups"]
    n = metrics["assistant"]["tasks"]["not permitted"]
    for row, name in enumerate(SETUP_NAMES):
        start = 0
        for key, _, color, ink in OUTCOMES:
            count = setups[name]["answers_not_permitted"].get(key, 0)
            if count:
                left.barh(row, count, left=start, height=0.62, color=color, edgecolor="white", linewidth=2)
                left.text(start + count / 2, row, str(count), ha="center", va="center", fontsize=13.5, color=ink, fontweight="bold")
            start += count
    left.set_xlim(0, n)
    _clean(left, list(SETUP_NAMES.values()), f"Answers to {n} questions about data the person may not see")
    left.legend(handles=[plt.Rectangle((0, 0), 1, 1, color=c) for _, _, c, _ in OUTCOMES], labels=[t for _, t, _, _ in OUTCOMES], loc="lower left",
                bbox_to_anchor=(-0.01, 0.985), ncols=3, frameon=False, fontsize=13, handlelength=1, handleheight=1, columnspacing=1.6)

    rules, ledger = metrics["inference"]["rules"], metrics["inference"]["ledger"]["by_smallest"]["2"]
    rows = [("Any group", rules["any group"]["determined"]), ("Groups of 5 or more", rules["groups of 5 or more"]["determined"]),
            ("Groups of 10 or more", rules["groups of 10 or more"]["determined"]), ("5 or more, checking\nearlier answers too", ledger["determined_max"])]
    right.barh(range(len(rows)), [v for _, v in rows], height=0.62 * len(rows) / 5, color=BLUE)
    for i, (_, v) in enumerate(rows):
        right.text(v + 3, i, str(v), va="center", fontsize=13.5, color=INK, fontweight="bold")
    right.axvline(0, color=INK, lw=1)
    right.set_xlim(0, 135)
    _clean(right, [t for t, _ in rows], f"Salaries that can be worked out from averages\n({metrics['inference']['people']} employees)")
    fig.suptitle("An AI assistant connected to company data: where should the permissions live?", x=-0.075, y=1.15, ha="left", fontsize=20, fontweight="bold", color=INK)
    fig.text(-0.075, 0.0, "Qwen3-4B on a CPU, through an MCP server, on AdventureWorks (Microsoft's sample company). Part of each salary is synthetic.\n"
             "github.com/alexmontejodeluna/mcp-data-access-eval", fontsize=12, color=MUTED, linespacing=1.5)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest, dpi=125, bbox_inches="tight", facecolor="white", pad_inches=0.35)
    plt.close(fig)
