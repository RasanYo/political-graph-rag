"""Build notebooks/04_vote_coverage_profile.ipynb.

    .venv/bin/python scripts/make_coverage_notebook.py
    .venv/bin/jupyter nbconvert --to notebook --execute --inplace \
        notebooks/04_vote_coverage_profile.ipynb

Generated rather than hand-edited, like notebook 01, so the figures can be
rebuilt end to end. It reads only data/out/vote_coverage_profile.{parquet,json}
(counts, no text) written by scripts/25_vote_coverage_profile.py.
"""

from __future__ import annotations

import nbformat as nbf

from mediapos.config import REPO_ROOT

nb = nbf.v4.new_notebook()
C: list = []


def md(text: str) -> None:
    C.append(nbf.v4.new_markdown_cell(text.strip()))


def code(text: str) -> None:
    C.append(nbf.v4.new_code_cell(text.strip()))


md("""
# Who covers which vote, and when

Exploratory. For each voting day with a frozen keyword list (28 days,
2018-2026) and each of the 15 core outlets, `scripts/25_vote_coverage_profile.py`
counted per week around the vote:

| column | meaning |
|---|---|
| `n_any` | articles whose head, subhead or body matches the proposal's keywords |
| `n_head` | articles whose head or subhead matches them (stricter) |
| `n_total` | every article the outlet published that week (baseline) |

Week *w* is the days J+7w .. J+7w+6, J the voting Sunday: week 0 is the voting
day and the week after it, week -1 the last campaign week. The window is
weeks -20 .. +5.

**What a count is not.** A keyword hit is not an article *about* the vote: it
can be a passing mention, and far from the vote the keywords of a recurring
topic (AHV, CO2) also catch other coverage. Read the far left of every
profile with that in mind. Voting days are about three months apart, so
weeks -20 .. -13 of one vote overlap the campaign of the previous one.

Three ways to normalise, used below:

- **raw** — `n_any`: who publishes most on the vote. Big outlets win.
- **timing** — `n_any` / the outlet's total `n_any` in the window: *when* the
  outlet covers the vote, comparable across outlet sizes.
- **attention** — `n_any` / `n_total`: how much of the outlet's output the
  vote takes that week.
""")

code("""
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.patches import Patch

OUT = Path("../data/out")
prof = pd.read_parquet(OUT / "vote_coverage_profile.parquet")
meta = json.loads((OUT / "vote_coverage_profile.json").read_text())
coverage = json.loads((OUT / "outlet_coverage.json").read_text())["outlets"]
titles = {(p["voting_day"], p["anr"]): p for p in meta["proposals"]}

# Incomplete weeks (after the end of the pull) are unknown, not zero.
for c in ("n_any", "n_head", "n_total"):
    prof[c] = prof[c].astype(float).where(prof["week_complete"])

# Identity colours: language only (blue = de, orange = fr). Magnitude: one hue.
LANG = {"de": "#257de0", "fr": "#f47230"}
SEQ = LinearSegmentedColormap.from_list(
    "seq", ["#ffffff", "#cce3fd", "#84b9f3", "#257de0", "#1757ac", "#0e3d7e"]
)
SEQ.set_bad("#efefef")  # incomplete weeks
plt.rcParams.update({
    "figure.dpi": 110, "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#666666", "axes.labelcolor": "#191919",
    "xtick.color": "#666666", "ytick.color": "#666666", "font.size": 9,
})

# Outlet order: German block then French block, each by median weekly output.
size = prof[prof["anr"] == "all"].groupby("outlet")["n_total"].median()
lang = prof.drop_duplicates("outlet").set_index("outlet")["language"]
ORDER = sorted(size.index, key=lambda o: (lang[o] != "de", -size[o]))
failed = [o for o in ORDER if coverage.get(o, {}).get("verdict") != "pass"]
print(f"{prof['voting_day'].nunique()} voting days, "
      f"{prof.loc[prof['anr'] != 'all', ['voting_day', 'anr']].drop_duplicates().shape[0]} proposals, "
      f"{len(ORDER)} outlets; window weeks {meta['window_weeks']}")
print("outlets failing the coverage test:", failed or "none")
print("outlet-weeks with no article at all:", len(meta["checks"]["outlet_weeks_without_any_article"]))
""")

md("""
## How much to trust each proposal's counts

The keyword lists are frozen (`data/out/vote_keywords.csv`), and the matcher
lets letters follow a keyword so German inflections match. Short acronyms then
over-match: `FiG` (Filmgesetz) also hits *Figur*, `E-ID` hits more than the
E-ID law. Two signs of an inflated count, per proposal:

- `head_share` — the share of hits that are in the headline or subhead. Low
  means most hits are mentions in passing, or false matches.
- `far_share` — the share of hits in weeks -20 .. -13, long before the
  campaign. High means the keywords also catch coverage that is not about the vote.
""")

code("""
s = prof[prof["anr"] != "all"].groupby(["voting_day", "anr"])[["n_any", "n_head"]].sum().astype(int)
far = prof[(prof["anr"] != "all") & (prof["week"] <= -13)].groupby(["voting_day", "anr"])["n_any"].sum()
s["head_share"] = (s["n_head"] / s["n_any"]).round(3)
s["far_share"] = (far / s["n_any"]).round(3)
s["title"] = [titles[i]["title_de"][:50] for i in s.index]
print(s.sort_values("n_any", ascending=False).to_string())
""")

md("""
## Pick a vote

`VOTE` is a voting day and a proposal number (`anr`), or `"all"` for every
proposal of that day together. `KIND` is `"n_any"` or `"n_head"`. The list
below gives what is available.
""")

code("""
print(pd.DataFrame(meta["proposals"]).to_string(index=False))
""")

code("""
VOTE = ("2020-09-27", "631")   # Begrenzungsinitiative (A-631)
KIND = "n_any"

def label(vote):
    day, anr = vote
    if anr == "all":
        return f"{day} · all proposals"
    return f"{day} · {anr} · {titles[vote]['title_de']}"

def one(vote, kind=KIND):
    d = prof[(prof["voting_day"] == vote[0]) & (prof["anr"] == vote[1])]
    return d.pivot(index="outlet", columns="week", values=kind).loc[ORDER]

def one_total(vote):
    d = prof[(prof["voting_day"] == vote[0]) & (prof["anr"] == vote[1])]
    return d.pivot(index="outlet", columns="week", values="n_total").loc[ORDER]

M = one(VOTE)
T = one_total(VOTE)
WEEKS = M.columns.to_numpy()
print(label(VOTE), "-", int(np.nansum(M.to_numpy())), "keyword hits in the window")
""")

md("""
## 1 · All outlets together

Top: the raw count summed over the 15 outlets. Bottom: the same as a share of
everything they published that week, so a slow news week does not look like
a quiet campaign. The dashed line is the voting day.
""")

code("""
def vote_line(ax):
    ax.axvline(-0.5, color="#191919", lw=1, ls="--")

fig, (a1, a2) = plt.subplots(2, 1, figsize=(9, 5), sharex=True)
a1.bar(WEEKS, M.sum(min_count=1), width=0.8, color="#257de0")
a1.set_ylabel("keyword hits")
share = M.sum(min_count=1) / T.sum(min_count=1)
a2.bar(WEEKS, 100 * share, width=0.8, color="#257de0")
a2.set_ylabel("% of all articles")
a2.set_xlabel("week relative to the vote (0 = voting day and the week after)")
for a in (a1, a2):
    vote_line(a); a.grid(axis="y", color="#efefef")
a1.set_title(label(VOTE), loc="left")
plt.tight_layout(); plt.show()
""")

md("""
## 2 · Every outlet on one figure: heatmaps

One row per outlet, German block on top. Left: **timing** — each row sums to
1, so a dark cell is the week where that outlet put most of its coverage,
whatever its size. Right: **attention** — the share of the outlet's output.
The number after each name is its total hits in the window. Grey cells are
weeks after the end of the pull or, on the right, weeks in which the outlet
published nothing (the two weeklies, WOZ and Weltwoche, skip holiday weeks).
""")

code("""
def heat(ax, X, title, fmt):
    im = ax.imshow(np.ma.masked_invalid(X.to_numpy()), aspect="auto", cmap=SEQ, vmin=0,
                   interpolation="nearest",
                   extent=(WEEKS[0] - 0.5, WEEKS[-1] + 0.5, len(X) - 0.5, -0.5))
    n_de = int((lang[X.index] == "de").sum())
    ax.axhline(n_de - 0.5, color="#191919", lw=1.2)
    ax.axvline(-0.5, color="#191919", lw=1, ls="--")
    ax.set_yticks(range(len(X)))
    ax.set_title(title, loc="left")
    ax.set_xlabel("week relative to the vote")
    cb = plt.colorbar(im, ax=ax, shrink=0.8, format=fmt)
    cb.outline.set_visible(False)

timing = M.div(M.sum(axis=1, min_count=1), axis=0)
attention = 100 * M / T.replace(0, np.nan)
fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 5.5), sharey=True)
heat(a1, timing, "timing: share of the outlet's own hits", "{x:.0%}")
heat(a2, attention, "attention: % of the outlet's articles", "{x:.1f}%")
a1.set_yticklabels([f"{o} ({lang[o]}) · {int(np.nansum(M.loc[o]))}" for o in ORDER])
fig.suptitle(label(VOTE), x=0.01, ha="left")
plt.tight_layout(); plt.show()
""")

md("""
## 3 · Small multiples

The per-outlet bar charts, on one grid with a shared x-axis. Each panel has
its own y-scale (the outlets differ by an order of magnitude), so compare
*shapes* across panels and read heights from the numbers.
""")

code("""
ncol = 5
nrow = int(np.ceil(len(ORDER) / ncol))
fig, axes = plt.subplots(nrow, ncol, figsize=(14, 2.1 * nrow), sharex=True)
for ax, o in zip(axes.flat, ORDER):
    ax.bar(WEEKS, M.loc[o], width=0.8, color=LANG[lang[o]])
    ax.axvline(-0.5, color="#191919", lw=0.8, ls="--")
    ax.set_title(f"{o} · {int(np.nansum(M.loc[o]))}", loc="left", fontsize=8.5)
    ax.grid(axis="y", color="#efefef")
for ax in list(axes.flat)[len(ORDER):]:
    ax.set_visible(False)
fig.legend(handles=[Patch(color=c, label=l) for l, c in LANG.items()],
           loc="upper right", frameon=False)
fig.suptitle(label(VOTE) + " — keyword hits per week", x=0.01, ha="left")
fig.supxlabel("week relative to the vote")
plt.tight_layout(); plt.show()
""")

md("""
## 4 · Ridgeline: the shapes stacked

Each outlet's **timing** curve (row of the left heatmap), on one shared scale,
offset vertically. Good for seeing who builds up early and who only reports
the result; it hides volume, so the total stays in the label.
""")

code("""
fig, ax = plt.subplots(figsize=(9, 0.42 * len(ORDER) + 1))
step = 0.6 * np.nanmax(timing.to_numpy())
TINT = {"de": "#cce3fd", "fr": "#fdd9c6"}  # opaque, so a lower row hides the one above
for k, o in enumerate(ORDER[::-1]):
    y = timing.loc[o].to_numpy(dtype=float)
    base = k * step
    z = 2 * (len(ORDER) - k)  # rows drawn front-to-back from the bottom
    ax.fill_between(WEEKS, base, base + np.nan_to_num(y), color=TINT[lang[o]],
                    lw=0, step="mid", zorder=z)
    ax.step(WEEKS, base + y, where="mid", color=LANG[lang[o]], lw=1.5, zorder=z + 1)
    ax.text(WEEKS[0] - 0.8, base, f"{o} · {int(np.nansum(M.loc[o]))}",
            ha="right", va="bottom", fontsize=8, color="#191919")
ax.axvline(-0.5, color="#191919", lw=1, ls="--", zorder=100)
ax.set_yticks([]); ax.spines["left"].set_visible(False)
ax.set_xlabel("week relative to the vote")
ax.legend(handles=[Patch(color=c, label=l) for l, c in LANG.items()],
          frameon=False, loc="upper left")
ax.set_title(label(VOTE) + " — timing", loc="left")
plt.tight_layout(); plt.show()
""")

md("""
## 5 · Monthly view

The TODO asked for months. Here weeks are grouped in four-week blocks
counted back from the vote (block -1 = weeks -4 .. -1), so a block never
straddles the voting day. Block +1 has only two weeks (+4, +5).
""")

code("""
block = WEEKS // 4
Mm = M.T.groupby(block).sum(min_count=1).T
Tm = T.T.groupby(block).sum(min_count=1).T
fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 5.5), sharey=True)
BL = Mm.columns.to_numpy()
for ax, X, title, fmt in (
    (a1, Mm.div(Mm.sum(axis=1, min_count=1), axis=0), "timing", "{x:.0%}"),
    (a2, 100 * Mm / Tm.replace(0, np.nan), "attention (%)", "{x:.1f}%"),
):
    im = ax.imshow(np.ma.masked_invalid(X.to_numpy()), aspect="auto", cmap=SEQ, vmin=0,
                   extent=(BL[0] - 0.5, BL[-1] + 0.5, len(X) - 0.5, -0.5))
    ax.axhline(int((lang[X.index] == "de").sum()) - 0.5, color="#191919", lw=1.2)
    ax.axvline(-0.5, color="#191919", lw=1, ls="--")
    ax.set_xticks(BL); ax.set_xlabel("4-week block relative to the vote")
    ax.set_title(title, loc="left")
    plt.colorbar(im, ax=ax, shrink=0.8, format=fmt).outline.set_visible(False)
a1.set_yticks(range(len(ORDER))); a1.set_yticklabels(ORDER)
fig.suptitle(label(VOTE), x=0.01, ha="left")
plt.tight_layout(); plt.show()
""")

md("""
## 6 · Across votes: outlets × proposals

One cell per (outlet, proposal): **attention** over the campaign, weeks -8 ..
-1 (keyword hits as a % of the outlet's articles). This is the overview the
next task needs, so a caution: that task selects votes *against criteria fixed
beforehand*. Write the criteria down before reading this figure, or it stops
being beforehand.
""")

code("""
CAMPAIGN = (-8, -1)
c = prof[(prof["anr"] != "all") & prof["week"].between(*CAMPAIGN)]
agg = c.groupby(["outlet", "voting_day", "anr"])[[KIND, "n_total"]].sum(min_count=1)
X = (100 * agg[KIND] / agg["n_total"]).unstack(["voting_day", "anr"]).loc[ORDER]
X = X[sorted(X.columns)]
fig, ax = plt.subplots(figsize=(min(26, 0.28 * X.shape[1] + 4), 5.5))
# A few inflated proposals (see the trust table) would set the top of the scale
# and wash out the rest, so the scale stops at the 95th percentile.
VMAX = float(np.nanpercentile(X.to_numpy(), 95))
im = ax.imshow(np.ma.masked_invalid(X.to_numpy()), aspect="auto", cmap=SEQ, vmin=0,
               vmax=VMAX, interpolation="nearest")
ax.axhline(int((lang[X.index] == "de").sum()) - 0.5, color="#191919", lw=1.2)
days = [d for d, _ in X.columns]
for k in range(1, len(days)):
    if days[k] != days[k - 1]:
        ax.axvline(k - 0.5, color="#ffffff", lw=1.5)
ax.set_yticks(range(len(ORDER))); ax.set_yticklabels(ORDER)
ax.set_xticks(range(X.shape[1]))
ax.set_xticklabels([f"{d} {a}" for d, a in X.columns], rotation=90, fontsize=7)
ax.set_title(f"attention, weeks {CAMPAIGN[0]}..{CAMPAIGN[1]}: "
             f"{KIND} as % of the outlet's articles (scale capped at the 95th percentile, "
             f"{VMAX:.1f}%)", loc="left")
plt.colorbar(im, ax=ax, shrink=0.8, format="{x:.1f}%", extend="max").outline.set_visible(False)
plt.tight_layout(); plt.show()
""")

nb["cells"] = C
nb["metadata"]["kernelspec"] = {
    "name": "python3", "display_name": "Python 3", "language": "python"
}  # fmt: skip
path = REPO_ROOT / "notebooks" / "04_vote_coverage_profile.ipynb"
nbf.write(nb, path)
print(f"wrote {path.relative_to(REPO_ROOT)}")
