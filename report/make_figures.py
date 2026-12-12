"""Generate report figures from results/tierA_eval.csv and S6T replay JSONs."""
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


def load_tier_a(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def mean(values):
    return float(np.mean(values)) if values else float("nan")


def fig_tier_a(rows, out_path):
    acc, lds = [], []
    for m in METHODS:
        sub = [r for r in rows if r["method"] == m]
        acc.append(mean([float(r["top1_correct"]) for r in sub]))
        lds.append(mean([float(r["lds"]) for r in sub if r["lds"] != ""]))

    x = np.arange(len(METHODS))
    w = 0.38
    fig, ax = plt.subplots(figsize=(6.5, 3.2))
    bars_acc = ax.bar(x - w / 2, acc, w, label="mean top-1 accuracy", color="#2a6f97")
    bars_lds = ax.bar(x + w / 2, lds, w, label="mean LDS", color="#e07a5f")

    for bars in (bars_acc, bars_lds):
        for b in bars:
            h = b.get_height()
            ax.text(b.get_x() + b.get_width() / 2, max(h, 0) + 0.02, f"{h:.2f}",
                    ha="center", va="bottom", fontsize=9)

    ax.set_xticks(x)
    ax.set_xticklabels(METHODS, fontsize=11, rotation=18, ha="right")
    ax.tick_params(axis="y", labelsize=11)
    ax.set_ylim(0, 1)
    ax.set_ylabel("score", fontsize=11)
    ax.set_title("Tier A: attribution against analytic ground truth (27 cases)",
                 fontsize=11, pad=24)
    ax.legend(fontsize=9, frameon=False)
    fig.tight_layout()
    fig.savefig(out_path, dpi=200, bbox_inches="tight")
    plt.close(fig)


def fig_s6t(out_path):
    files = sorted(glob.glob(os.path.join(ROOT, "runs", "real-S6T-*/replay/attribution_k16_*.json")))
    records = []
    for f in files:
        with open(f) as fh:
            data = json.load(fh)
        label = os.path.basename(os.path.dirname(os.path.dirname(f)))
        records.append((label.replace("real-", ""), data))

    coalitions = ["none", "operator", "peer", "operator+peer"]
    colors = ["#bdbdbd", "#2a6f97", "#81b29a", "#e07a5f"]
    w = 0.18
    x = np.arange(len(records))

    fig, ax = plt.subplots(figsize=(6.5, 3.2))
    for i, c in enumerate(coalitions):
        vals = [r[1]["coalition_values"].get(c, 0.0) for r in records]
        ax.bar(x + (i - 1.5) * w, vals, w, label=f"v({c})", color=colors[i])

    for agg, marker, color in (("operator", "D", "#c1121f"), ("peer", "o", "#6a4c93")):
        phi = np.array([r[1]["shapley"][agg] for r in records])
        ci = np.array([r[1]["shapley_ci"][agg] for r in records])
        yerr = np.vstack([phi - ci[:, 0], ci[:, 1] - phi])
        offset = {c: k for k, c in enumerate(coalitions)}[agg]
        ax.errorbar(x + (offset - 1.5) * w, phi, yerr=yerr, fmt=marker, color=color,
                    ecolor=color, elinewidth=1, capsize=3, markersize=4,
                    label=f"Shapley phi({agg}) 95% CI")

    ax.set_xticks(x)
    ax.set_xticklabels([r[0] for r in records], fontsize=11)
    ax.tick_params(axis="y", labelsize=11)
    ax.set_ylabel("value", fontsize=11)
    ax.margins(y=0.18)
    ax.set_title("S6T re-attribution at k=16", fontsize=11)
    ax.legend(fontsize=8, frameon=False, ncol=2)
    fig.tight_layout()
    fig.savefig(out_path, dpi=200)
    plt.close(fig)


def main():
    rows = load_tier_a(os.path.join(ROOT, "results", "tierA_eval.csv"))
    fig_tier_a(rows, os.path.join(HERE, "fig_tierA.png"))
    fig_s6t(os.path.join(HERE, "fig_s6t.png"))


if __name__ == "__main__":
    main()
