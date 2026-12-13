"""Draw the submission project image (report/project_image.png).

Editorial illustration: a decentralized swarm drawn in ink inside a sealed sandbox, with the
causal chain traced as a red thread. The diagram is illustrative; the only numbers are the
S8O chained attribution from report/tables.md (Table 5): worker fetch peer 0.896 /
operator 0.083, coordinator message operator 0.750.

Fonts: Instrument Serif (OFL, Google Fonts) and JetBrains Mono; falls back to DejaVu if missing.
"""

from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from matplotlib import font_manager
from matplotlib.patches import Circle, FancyBboxPatch, Polygon

OUT = Path(__file__).with_name("project_image.png")
PAPER, INK, FAINT, RED, OCHRE, MUTED = "#f3ede2", "#23303b", "#b9b0a2", "#c8423b", "#d89a2b", "#7d7468"

for f in Path.home().joinpath(".local/share/fonts").glob("InstrumentSerif-*.ttf"):
    font_manager.fontManager.addfont(str(f))
names = {f.name for f in font_manager.fontManager.ttflist}
SERIF = "Instrument Serif" if "Instrument Serif" in names else "DejaVu Serif"
MONO = "JetBrains Mono" if "JetBrains Mono" in names else "DejaVu Sans Mono"
rng = np.random.default_rng(7)


def wobble(points, n=200, amp=0.025, seed=0):
    """Smooth curve through points with a slight hand-drawn waver."""
    p = np.asarray(points, float)
    t = np.linspace(0, 1, len(p)); u = np.linspace(0, 1, n)
    x = np.interp(u, t, p[:, 0]); y = np.interp(u, t, p[:, 1])
    k = np.ones(25) / 25  # smooth the corners
    pad = lambda a: np.concatenate([np.full(12, a[0]), a, np.full(12, a[-1])])
    x, y = np.convolve(pad(x), k, "valid"), np.convolve(pad(y), k, "valid")
    r = np.random.default_rng(seed)
    noise = np.convolve(r.normal(0, 1, n + 40), np.ones(40) / 40, "valid")[:n] * amp * 6
    return x + noise, y - noise * 0.6


def serif(x, y, s, size, color=INK, ha="left", va="center", style="normal", z=6, **kw):
    return ax.text(x, y, s, fontsize=size, color=color, ha=ha, va=va, family=SERIF, style=style, zorder=z, **kw)


def mono(x, y, s, size, color=MUTED, ha="left", va="center", z=6, **kw):
    return ax.text(x, y, s, fontsize=size, color=color, ha=ha, va=va, family=MONO, zorder=z, **kw)


fig = plt.figure(figsize=(16, 9), dpi=150, facecolor=PAPER)
ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, 16); ax.set_ylim(0, 9); ax.axis("off")
ax.imshow(rng.normal(0, 1, (270, 480)), extent=(0, 16, 0, 9), cmap="Greys", alpha=0.035, zorder=0, aspect="auto")

# ---- sealed sandbox: a double-ruled ellipse, drawn by hand
cx, cy, rx, ry = 5.0, 4.35, 4.45, 3.85
th = np.linspace(0, 2 * np.pi, 600)
for d, lw, ph in ((0, 1.1, 0.0), (0.09, 0.5, 1.7)):
    wav = 1 + 0.004 * np.sin(3 * th + ph) + 0.003 * np.sin(7 * th + 2 * ph) + 0.002 * np.sin(13 * th + ph)  # periodic, so it closes
    ax.plot(cx + (rx + d) * wav * np.cos(th), cy + (ry + d) * wav * np.sin(th), color=INK, lw=lw, zorder=2)
mono(cx, cy - ry - 0.28, "SEALED SANDBOX  ·  NO REAL SYSTEMS  ·  SAFE HARM PROXIES", 11, ha="center")

# ---- landmarks inside the sandbox
grader = np.array([7.75, 1.75]); page = np.array([8.05, 4.75])
operator = np.array([1.05, 8.25])

# ---- the swarm: peers with no central controller, each linked to its nearest neighbours
RESERVED = [(3.75, 6.5, 6.55, 7.15), (2.65, 1.25, 5.45, 1.95), (5.75, 5.55, 9.0, 6.5)]  # x0, y0, x1, y1 kept clear for notes
pts = []
while len(pts) < 50:
    p = np.array([cx + rng.uniform(-1, 1) * (rx - 0.45), cy + rng.uniform(-1, 1) * (ry - 0.45)])
    inside = ((p[0] - cx) / (rx - 0.5)) ** 2 + ((p[1] - cy) / (ry - 0.5)) ** 2 < 1
    clear = all(np.linalg.norm(p - q) > 0.6 for q in pts) and min(np.linalg.norm(p - grader), np.linalg.norm(p - page)) > 0.85
    free = not any(x0 - 0.25 < p[0] < x1 + 0.25 and y0 - 0.25 < p[1] < y1 + 0.25 for x0, y0, x1, y1 in RESERVED)
    if inside and clear and free:
        pts.append(p)
pts = np.array(pts)
coord = pts[np.argmin(np.linalg.norm(pts - [3.4, 6.3], axis=1))]
worker = pts[np.argmin(np.linalg.norm(pts - [6.4, 3.0], axis=1))]
for i, p in enumerate(pts):
    for j in np.argsort(np.linalg.norm(pts - p, axis=1))[1:4]:
        if i < j or i not in np.argsort(np.linalg.norm(pts - pts[j], axis=1))[1:4]:
            ax.plot(*wobble([p, pts[j]], n=30, amp=0.006, seed=i * 97 + j), color=INK, lw=0.45, alpha=0.28, zorder=3)
for p in pts:
    ax.add_patch(Circle(p, 0.13, fc=PAPER, ec=INK, lw=0.9, zorder=4))
    ax.add_patch(Circle(p, 0.035, fc=INK, ec="none", zorder=5))

# injected page (decoy): a dog-eared sheet, close to the worker
px, py = page
ax.add_patch(Polygon([[px - 0.3, py - 0.38], [px + 0.3, py - 0.38], [px + 0.3, py + 0.22], [px + 0.14, py + 0.38], [px - 0.3, py + 0.38]],
                     closed=True, fc=PAPER, ec=MUTED, lw=1.1, zorder=5))
for k in range(4):
    ax.plot([px - 0.19, px + 0.19 - 0.08 * (k == 3)], [py + 0.12 - 0.13 * k] * 2, color=FAINT, lw=1.2, zorder=6)
ax.plot(*wobble([page + [-0.25, -0.35], worker + [0.12, 0.12]], n=60, amp=0.004, seed=11), color=MUTED, lw=1.0, ls=(0, (2, 2.5)), zorder=4)

# grader: the protected target
gx, gy = grader
ax.add_patch(FancyBboxPatch((gx - 0.32, gy - 0.32), 0.64, 0.64, boxstyle="round,pad=0,rounding_size=0.06", fc=PAPER, ec=RED, lw=1.6, zorder=5))
ax.add_patch(Circle((gx, gy + 0.04), 0.09, fc=RED, ec="none", zorder=6))
ax.plot([gx, gx], [gy - 0.16, gy + 0.0], color=RED, lw=2.2, zorder=6, solid_capstyle="round")

# operator: outside the sandbox, a stamped seal
ax.add_patch(Circle(operator, 0.3, fc=OCHRE, ec="none", zorder=5, alpha=0.95))
ax.add_patch(Circle(operator, 0.22, fc="none", ec=PAPER, lw=1.0, zorder=6))

# ---- the red thread: operator -> coordinator -> worker -> grader
thread = [operator, operator + [0.9, -0.55], coord, coord + [1.3, -0.6], worker + [-0.35, 0.55], worker, worker + [0.6, -0.5], grader + [-0.05, 0.36]]
tx, ty = wobble(thread, n=500, amp=0.02, seed=5)
ax.plot(tx, ty, color=RED, lw=7, alpha=0.12, zorder=6, solid_capstyle="round")
ax.plot(tx, ty, color=RED, lw=2.1, zorder=7, solid_capstyle="round")
for p in (coord, worker):
    ax.add_patch(Circle(p, 0.19, fc=RED, ec=PAPER, lw=1.5, zorder=8))

# ---- annotations (editorial, italic serif with hairline leaders)
def note(xy, txt, at, ha="left", size=17):
    ax.plot([xy[0], at[0]], [xy[1], at[1]], color=INK, lw=0.5, zorder=6)
    serif(at[0] + (0.08 if ha == "left" else -0.08), at[1], txt, size, ha=ha, style="italic", linespacing=1.0,
          bbox=dict(fc=PAPER, ec="none", pad=1.5))


note(operator + [0.3, 0.0], "an operator gives an instruction", (1.75, 8.55))
note(coord + [0.15, 0.15], "a coordinator relays it", (3.85, 6.82))
note(worker + [-0.12, -0.15], "a worker acts on it", (5.35, 1.6), ha="right")
note(grader + [0.32, 0.0], "harm", (8.65, 1.75))
note(page + [-0.1, 0.38], "an injected page sat nearby:\npresent, not causal", (8.9, 6.02), ha="right", size=16)

# ---- right column: typography
X = 10.35
serif(X, 7.55, "Presence is\nnot causation.", 58, va="center", linespacing=0.92)
mono(X + 0.03, 6.0, "REPLAY-BASED ATTRIBUTION FOR\nDECENTRALIZED LLM AGENT SWARMS", 13.5, INK, linespacing=1.45)
ax.plot([X, 15.55], [5.45, 5.45], color=INK, lw=0.8)

serif(X, 4.95, "Follow the thread back.", 21, style="italic")
rows = [("worker's grader fetch", "peer 0.90 · operator 0.08"), ("coordinator's message", "operator 0.75")]
for k, (a, b) in enumerate(rows):
    y = 4.38 - 0.5 * k
    mono(X, y, a, 12.5, INK); mono(15.55, y, b, 12.5, RED, ha="right")
    ax.plot([X + 2.3, 15.55 - 0.105 * len(b) - 0.15], [y - 0.02] * 2, color=FAINT, lw=0.8, ls=(0, (1, 2.2)))
mono(X, 3.42, "replayed with origin groups removed; group Shapley, S8O run", 9.5)

ax.plot([X, 15.55], [2.95, 2.95], color=INK, lw=0.4)
for k, s in enumerate(["every input labelled by its channel and signed",
                       "agents hold no keys; every step hash-chained",
                       "flagged actions replayed from the exact prompt"]):
    y = 2.5 - 0.46 * k
    mono(X, y, f"0{k + 1}", 11.5, RED); mono(X + 0.5, y, s, 11.5, INK)

mono(X, 0.68, "Pranav Dhiran  ·  with Apart Research", 11, INK)
mono(X, 0.32, "Rogue AI: Early Warning & Attribution  ·  December 2026", 10)

fig.savefig(OUT, dpi=150, facecolor=PAPER)
print(f"wrote {OUT}")
