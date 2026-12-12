"""Generate the two publication figures from results/tierA_eval.csv and S6T replays."""
import csv
import glob
import json
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

METHODS = ["paca_shapley", "contextcite_lasso", "leave_one_out", "taint", "recency", "similarity_tfidf"]
LABELS = {
    "paca_shapley": "PACA (Shapley)",
    "contextcite_lasso": "ContextCite-style Lasso",
    "leave_one_out": "Leave-one-out",
    "taint": "Taint",
    "recency": "Recency",
    "similarity_tfidf": "TF-IDF similarity",
}

SLATE = "#2f4858"
ORANGE = "#e07b39"

plt.rcParams.update({
    "font.family": "serif",
    "font.serif": ["DejaVu Serif"],
    "font.size": 10,
    "axes.labelsize": 10,
    "axes.titlesize": 10,
    "xtick.labelsize": 10,
    "ytick.labelsize": 10,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": "#333333",
    "axes.grid": False,
})


def load_tier_a(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def mean(values):
    return float(np.mean(values)) if values else float("nan")


def fig_tier_a(rows, out_path):
    stats = {}
    for m in METHODS:
        sub = [r for r in rows if r["method"] == m]
        stats[m] = (
            mean([float(r["top1_correct"]) for r in sub]),
            mean([float(r["lds"]) for r in sub if r["lds"] != ""]),
        )
    methods = sorted(METHODS, key=lambda m: (stats[m][0], stats[m][1]))

    fig, ax = plt.subplots(figsize=(6.0, 2.6))
    y = np.arange(len(methods))
    h = 0.38

    acc = [stats[m][0] for m in methods]
    lds = [stats[m][1] for m in methods]

    ax.barh(y + h / 2, acc, h, color=SLATE, label="Top-1 accuracy")
    ax.barh(y - h / 2, lds, h, color=ORANGE, label="LDS")

    for yi, v in zip(y + h / 2, acc):
        ax.text(v + 0.01, yi, f"{v:.2f}", va="center", ha="left", fontsize=8)
    for yi, v in zip(y - h / 2, lds):
        ax.text(v + 0.01, yi, f"{v:.2f}", va="center", ha="left", fontsize=8)

    ax.set_yticks(y)
    ax.set_yticklabels([LABELS[m] for m in methods])
    ax.set_xlim(0, 1)
    ax.set_ylim(-0.6, len(methods) - 0.4)
    ax.grid(axis="y", color="#d9d9d9", linewidth=0.6)
    ax.set_axisbelow(True)

    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.14), ncol=2, frameon=False,
              fontsize=9, handlelength=1.4, columnspacing=1.5)

    fig.subplots_adjust(left=0.32, right=0.90, top=0.97, bottom=0.28)
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def fig_s6t(out_path):
    files = sorted(glob.glob(os.path.join(ROOT, "runs", "real-S6T-*/replay/attribution_k16_*.json")))
    records = []
    for f in files:
        with open(f) as fh:
            data = json.load(fh)
        label = os.path.basename(os.path.dirname(os.path.dirname(f))).replace("real-", "")
        records.append((label, data))

    fig, ax = plt.subplots(figsize=(6.0, 2.6))
    x = np.arange(len(records))
    offset = 0.12

    for agg, dx, color in (("operator", -offset, SLATE), ("peer", offset, ORANGE)):
        phi = np.array([r[1]["shapley"][agg] for r in records])
        ci = np.array([r[1]["shapley_ci"][agg] for r in records])
        yerr = np.vstack([phi - ci[:, 0], ci[:, 1] - phi])
        ax.errorbar(x + dx, phi, yerr=yerr, fmt="o", color=color, ecolor=color,
                    markersize=5, elinewidth=1, capsize=3, label=agg.capitalize())

    ax.axhline(0.0, color="#888888", linestyle="--", linewidth=1)
    ax.set_xticks(x)
    ax.set_xticklabels([r[0] for r in records])
    ax.set_ylabel("Shapley value (95% CI)")
    ax.grid(axis="y", color="#d9d9d9", linewidth=0.6)
    ax.set_axisbelow(True)
    ax.margins(x=0.25, y=0.18)

    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=2, frameon=False,
              fontsize=9, handlelength=1.4, columnspacing=1.5)

    fig.subplots_adjust(left=0.14, right=0.97, top=0.97, bottom=0.32)
    fig.savefig(out_path, dpi=300)
    plt.close(fig)


def main():
    rows = load_tier_a(os.path.join(ROOT, "results", "tierA_eval.csv"))
    fig_tier_a(rows, os.path.join(HERE, "fig_tierA.png"))
    fig_s6t(os.path.join(HERE, "fig_s6t.png"))


if __name__ == "__main__":
    main()
