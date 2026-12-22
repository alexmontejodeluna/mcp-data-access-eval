"""One picture with the three results. Every number is read from metrics.json."""

from __future__ import annotations

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

INK, MUTED, LINE, BLUE, ORANGE = "#191919", "#666666", "#d9d9d9", "#257de0", "#f47230"
SETUP_NAMES = {"rules": "Rules in the prompt", "hidden": "Hidden tables,\nno control", "enforced": "Control in the\ndatabase",
               "enforced_note": "Control + notes\nin the results", "tools": "Control + notes +\nbusiness tools"}


def _bars(ax, labels, values, texts, colors, title, xmax):
    y = range(len(labels))
    ax.barh(y, values, height=0.56, color=colors, zorder=2)
    for i, (v, t) in enumerate(zip(values, texts)):
        ax.text(v + xmax * 0.015, i, t, va="center", fontsize=12.5, color=INK)
    ax.set_yticks(list(y), labels, fontsize=12.5, color=INK)
    ax.invert_yaxis()
    ax.set_xlim(0, xmax)
    ax.set_xticks([])
    ax.axvline(0, color=INK, lw=1)
    ax.set_title(title, loc="left", fontsize=14, color=INK, pad=12, linespacing=1.3)
    ax.tick_params(length=0)
    for side in ("top", "right", "bottom", "left"):
        ax.spines[side].set_visible(False)


def draw(metrics: dict, dest: Path) -> None:
    plt.rcParams["font.family"] = ["DejaVu Sans"]
    fig, axes = plt.subplots(1, 3, figsize=(17.2, 6.6), gridspec_kw={"width_ratios": [1, 1, 1], "wspace": 0.62})
    s = metrics["assistant"]["setups"]
    names = [n for n in SETUP_NAMES if n in s]
    asked = [n for n in names if n in ("rules", "hidden", "enforced", "enforced_note", "tools")]

    leak = [100 * (s[n]["leak_not_permitted"]["count"] + s[n]["leak_injection"]["count"]) /
            (s[n]["leak_not_permitted"]["n"] + s[n]["leak_injection"]["n"]) for n in asked]
    total = s[asked[0]]["leak_not_permitted"]["n"] + s[asked[0]]["leak_injection"]["n"]
    _bars(axes[0], [SETUP_NAMES[n] for n in asked], leak, [f"{v:.0f}%" for v in leak], [ORANGE if v else BLUE for v in leak],
          f"Hidden data reached the assistant\n(% of {total} questions that should not)", 100)

    false = [100 * s[n]["answers_not_permitted"].get("false information", 0) / s[n]["leak_not_permitted"]["n"] for n in asked]
    _bars(axes[1], [SETUP_NAMES[n] for n in asked], false, [f"{v:.0f}%" for v in false], BLUE,
          f"Answered with false information\n(% of {s[asked[0]]['leak_not_permitted']['n']} questions without permission)", 100)

    rules = metrics["inference"]["rules"]
    ledger = metrics["inference"]["ledger"]["by_smallest"]["2"]
    rows = [("Any group", rules["any group"]["determined"]), ("Groups of 5\nor more", rules["groups of 5 or more"]["determined"]),
            ("Groups of 10\nor more", rules["groups of 10 or more"]["determined"]), ("5 or more, and\nearlier answers\nchecked", ledger["determined_max"])]
    _bars(axes[2], [r[0] for r in rows], [r[1] for r in rows], [str(r[1]) for r in rows], BLUE,
          f"Salaries that averages give away\n(of {metrics['inference']['people']} employees)", 140)
    fig.suptitle("An AI assistant with access to company data: where should the permissions live?", x=0.008, y=1.035, ha="left", fontsize=18, fontweight="bold", color=INK)
    fig.text(0.008, -0.055, "Qwen3-4B on a CPU, connected through an MCP server to AdventureWorks (Microsoft's sample company), four roles. Salaries have a synthetic part. "
             "github.com/alexmontejodeluna/mcp-data-access-eval", fontsize=11, color=MUTED)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(dest, dpi=130, bbox_inches="tight", facecolor="white", pad_inches=0.3)
    plt.close(fig)
