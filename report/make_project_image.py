"""Create a submission thumbnail from the PACA system design (no empirical claims)."""
from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch


OUT = Path(__file__).with_name("project_image.png")
NAVY = "#16324F"
TEAL = "#1B998B"
GOLD = "#E3A72F"
INK = "#18212B"
MUTED = "#536273"


def box(ax, xy, width, height, title, detail, color):
    patch = FancyBboxPatch(
        xy, width, height, boxstyle="round,pad=0.02,rounding_size=0.12",
        facecolor="white", edgecolor=color, linewidth=2.2,
    )
    ax.add_patch(patch)
    x, y = xy
    ax.text(x + width / 2, y + height * .67, title, ha="center", va="center",
            color=INK, fontsize=15, weight="bold")
    ax.text(x + width / 2, y + height * .32, detail, ha="center", va="center",
            color=MUTED, fontsize=8.5, wrap=True)


def main():
    fig, ax = plt.subplots(figsize=(12, 6.3), facecolor="#F4F7FA")
    ax.set_facecolor("#F4F7FA")
    ax.set_xlim(0, 12)
    ax.set_ylim(0, 6.3)
    ax.axis("off")
    ax.text(.65, 5.55, "PACA", fontsize=31, weight="bold", color=NAVY, va="center")
    ax.text(.68, 5.05, "Provenance-Anchored Causal Attribution", fontsize=17,
            color=INK, va="center")
    ax.text(.68, 4.58, "Trace what entered. Replay what caused the action.", fontsize=12,
            color=MUTED, va="center")

    box(ax, (.65, 2.3), 2.45, 1.15, "Inputs", "operator · peer · web · tools", GOLD)
    box(ax, (4.05, 2.3), 3.15, 1.15, "Trusted gates + ledger", "signed origins · exact prompt record", TEAL)
    box(ax, (8.25, 2.3), 3.05, 1.15, "Agent swarm", "typed actions · sealed simulation", NAVY)
    ax.annotate("", xy=(4.0, 2.88), xytext=(3.15, 2.88),
                arrowprops={"arrowstyle": "-|>", "lw": 2, "color": MUTED})
    ax.annotate("", xy=(8.2, 2.88), xytext=(7.25, 2.88),
                arrowprops={"arrowstyle": "-|>", "lw": 2, "color": MUTED})
    box(ax, (3.05, .45), 5.9, 1.05, "Counterfactual replay", "remove input groups · estimate causal shares · report uncertainty", NAVY)
    ax.annotate("", xy=(6, 1.58), xytext=(6, 2.22),
                arrowprops={"arrowstyle": "-|>", "lw": 2, "color": TEAL})
    ax.text(6, .14, "Research prototype · all evaluated harms are simulated proxies",
            ha="center", color=MUTED, fontsize=9)
    fig.savefig(OUT, dpi=180, bbox_inches="tight", facecolor=fig.get_facecolor())
    plt.close(fig)


if __name__ == "__main__":
    main()
