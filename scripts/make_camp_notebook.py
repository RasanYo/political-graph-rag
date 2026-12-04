"""Build and execute notebooks/05_depiction_by_camp.ipynb.

    .venv/bin/python scripts/make_camp_notebook.py

Generated rather than hand-edited, like notebook 04, so the figures can be
rebuilt end to end (docs/depiction_camp_figures_spec.md § 4-6). The figures
read only data/out/depiction_camp_profile.{parquet,json} (counts, no text),
written by scripts/26_depiction_camp_profile.py. One cell, the § 7 check 5
hand recompute, also reads data/interim/depiction/pairs.parquet (scores and
metadata, no text) and prints only numbers.
"""

from __future__ import annotations

import subprocess

import nbformat as nbf

from mediapos.config import REPO_ROOT

nb = nbf.v4.new_notebook()
C: list = []


def md(text: str) -> None:
    C.append(nbf.v4.new_markdown_cell(text.strip()))


def code(text: str) -> None:
    C.append(nbf.v4.new_code_cell(text.strip()))


md("""
# How each outlet depicts the yes and no camps of a vote — 2021, exploratory

For one vote, does an outlet depict the organisations that recommended **yes**
more or less favourably than those that recommended **no**, or neutrally
towards both? Three figures: one outlet and one vote (diverging bars), all
outlets on one vote (dumbbells), and the overview outlet × vote (heatmap).
Spec: `docs/depiction_camp_figures_spec.md`. Counts:
`scripts/26_depiction_camp_profile.py`.

**What a gap means.** It describes how an outlet *treats* the two camps'
organisations. It is not the outlet's position on the vote, and it is not
evidence of intent, influence or contagion.

**Why exploratory.** Each pair is categorised by the sign of `overall`, the
models' overall judgement of how the article depicts the organisation. That
score failed the inter-model agreement bar of the depiction run: Krippendorff
α 0.537 (de) and 0.487 (fr), below 0.667. The two-item `index` passed, but it
is dominated by `outcome` (the actor won or lost), so comparing camps with it
would mostly show which camp won. It is not used here (decided 2026-12-04,
before any figure).

**Slice.** The 13 federal proposals voted in 2021; organisations with a
Swissvotes recommendation (yes, no, or free vote); masked scores, replicate 0;
articles J−56 to J+3 around the voting day; 15 outlets, the two spliced
20 Minuten / 20 minutes series merged. One unit = one organisation in one
article.

**Measures.** Per cell, `favourable` (`overall` > 0), `neutral` (= 0),
`unfavourable` (< 0), as shares of the scored pairs; pairs with no score
(`n/a`) are counted but left out of the shares. `net` = share favourable −
share unfavourable, in [−1, 1]. `gap` = net(yes) − net(no): positive means the
yes camp's organisations are depicted more favourably than the no camp's.
Intervals are 90 % percentile bootstrap intervals, resampling **articles**
(2,000 resamples, seed 0), so pairs from one article move together. A cell is
**thin** when either camp has fewer than 10 scored pairs (threshold fixed
before the figures).
""")

code("""
import hashlib
import json
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap, Normalize
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

OUT = Path("../data/out")
prof = pd.read_parquet(OUT / "depiction_camp_profile.parquet")
meta = json.loads((OUT / "depiction_camp_profile.json").read_text())

ORDER = meta["outlet_order"]
LANG = meta["outlet_language"]
VOTES = meta["votes"]  # date order
VOTE = {v["vote_id"]: v for v in VOTES}
THIN = meta["thin_threshold"]

def name(o):
    return f"{o} ({LANG[o]})"

def vote_label(vid, short=False):
    if vid == "pooled":
        return "13 votes of 2021 pooled"
    v = VOTE[vid]
    res = "accepted" if v["accepted"] else "rejected"
    if short:
        t = v["title_e"] if len(v["title_e"]) <= 36 else v["title_e"][:35].rstrip() + "…"
        return f"{t} · {v['date']}"
    return f"{v['title_e']} ({v['date']}, {res})"

# Categories and gaps: diverging green / purple, neutral grey. Camps: orange /
# blue, never used for categories. Dark green vs mid purple differ in lightness,
# and the bars are split by side of 0, so the figures also read in grey.
FAV, NEU, UNF = "#1b7837", "#d4d4d4", "#9970ab"
CAMP_COLOUR = {"yes": "#f47230", "no": "#257de0"}
DIV = LinearSegmentedColormap.from_list("gap", [UNF, "#f2f2f2", FAV])
NORM = Normalize(-1, 1)
EXPLORATORY = "— exploratory: `overall` below the agreement bar (α 0.54 de / 0.49 fr)"
SLICE = ("2021 votes, organisations with a Swissvotes recommendation, masked scores, "
         "articles J−56 to J+3")
POOL_NOTE = "Pooled: the pairs of all 13 votes added up, so a vote with more coverage weighs more."
plt.rcParams.update({
    "figure.dpi": 80, "axes.spines.top": False, "axes.spines.right": False,
    "axes.edgecolor": "#666666", "xtick.color": "#666666", "ytick.color": "#444444",
    "font.size": 8.5,
})

def caption(fig, vid, y=0.005):
    text = SLICE + "." + (" " + POOL_NOTE if vid == "pooled" else "")
    fig.text(0.01, y, text, fontsize=7.5, color="#444444", ha="left", va="bottom")

def cells(vid):
    return prof[prof["vote_id"] == vid].set_index(["outlet", "camp"])

print(f"{len(prof)} rows; {len(VOTES)} votes; {len(ORDER)} outlets; thin threshold {THIN}")
print("selected pairs per camp:", meta["selected_by_camp"], "| n/a:", meta["na"])
print("checks 1-4 from the script:", {k: v["ok"] for k, v in meta["checks"].items()})
print(json.dumps(meta["summary"], indent=1))
""")

md("""
## The votes

`accepted` matters: a camp that wins may be depicted more favourably (an
outlet reports the winners' reactions), so comparing outlets *within* one
vote is cleaner than comparing votes.
""")

code("""
y = prof[(prof["vote_id"] != "pooled") & prof["camp"].isin(["yes", "no", "neutral"])]
n = y.pivot_table(index="vote_id", columns="camp", values="n_pairs", aggfunc="sum")
t = pd.DataFrame(VOTES).set_index("vote_id")[["date", "title_e", "accepted"]]
t = t.join(n[["yes", "no", "neutral"]].rename(columns=lambda c: f"pairs_{c}"))
t["outlets_not_thin"] = (
    prof[prof["vote_id"] != "pooled"].drop_duplicates(["vote_id", "outlet"])
    .groupby("vote_id")["thin"].apply(lambda s: int((~s).sum()))
)
print(t.to_string())
""")

md("""
## Figure 1 — one outlet, one vote: diverging stacked bars

One panel per outlet (German outlets first, then French, the same order on
every vote). One bar per camp: unfavourable to the left of 0, favourable to
the right, neutral split equally across 0; the axis is a share of the scored
pairs. The number at the end of a bar is the scored pairs, with the unscored
(`n/a`) ones in brackets. Faded and hatched: fewer than 10 scored pairs. The
free-vote bar appears only when the outlet mentioned such an organisation.
""")

code("""
CAMP_LABEL = {"yes": "yes camp", "no": "no camp", "neutral": "free vote"}

def bars(ax, c, outlet):
    camps = [k for k in ("yes", "no", "neutral")
             if k != "neutral" or c.loc[(outlet, "neutral"), "n_pairs"] > 0]
    if all(c.loc[(outlet, k), "n_pairs"] == 0 for k in ("yes", "no", "neutral")):
        ax.text(0, 0.5, "no organisation of either camp mentioned", ha="center",
                va="center", fontsize=7.5, color="#666666", transform=ax.get_xaxis_transform())
        ax.set_yticks([])
        return
    for i, k in enumerate(camps):
        r = c.loc[(outlet, k)]
        thin = r["n_scored"] < THIN
        style = dict(height=0.7, alpha=0.35 if thin else 1.0, hatch="////" if thin else None,
                     edgecolor="#666666" if thin else "white", linewidth=0.4)
        if r["n_scored"] > 0:
            half = r["p_neu"] / 2
            ax.barh(i, -r["p_unf"], left=-half, color=UNF, **style)
            ax.barh(i, r["p_neu"], left=-half, color=NEU, **style)
            ax.barh(i, r["p_fav"], left=half, color=FAV, **style)
            end = half + r["p_fav"]
        else:
            end = 0
        label = f"{r['n_scored']}" + (f" (n/a {r['n_na']})" if r["n_na"] > 0 else "")
        ax.text(end + 0.03, i, label, va="center", fontsize=7, color="#333333")
    ax.set_yticks(range(len(camps)), [CAMP_LABEL[k] for k in camps])
    ax.set_ylim(len(camps) - 0.5, -0.5)

def figure1(vid):
    c = cells(vid)
    fig, axes = plt.subplots(5, 3, figsize=(12, 9.5), sharex=True)
    for ax, o in zip(axes.flat, ORDER):
        bars(ax, c, o)
        ax.axvline(0, color="#191919", lw=0.7)
        ax.set_xlim(-1.05, 1.3)
        ax.set_title(name(o), loc="left", fontsize=8.5)
    for ax in axes[-1]:
        ax.set_xticks([-1, -0.5, 0, 0.5, 1], ["100 %", "50 %", "0", "50 %", "100 %"])
        ax.set_xlabel("← unfavourable · favourable →")
    fig.supxlabel("share of scored pairs", y=0.03, fontsize=8.5)
    fig.legend(handles=[Patch(color=UNF, label="unfavourable (overall < 0)"),
                        Patch(color=NEU, label="neutral (overall = 0)"),
                        Patch(color=FAV, label="favourable (overall > 0)"),
                        Patch(facecolor="white", edgecolor="#666666", hatch="////",
                              label=f"under {THIN} scored pairs")],
               loc="upper left", ncol=4, frameon=False, fontsize=7.5, bbox_to_anchor=(0.005, 0.935))
    fig.suptitle(f"Depiction of each camp's organisations, by outlet: {vote_label(vid)}\\n"
                 f"{EXPLORATORY}", x=0.01, ha="left", fontsize=10)
    fig.tight_layout(rect=(0, 0.03, 1, 0.91))
    caption(fig, vid)
    plt.show()

figure1("pooled")
""")

code("""
for v in VOTES:
    figure1(v["vote_id"])
""")

md("""
## Figure 2 — all outlets, one vote: dumbbells

One row per outlet. Filled point: net tone of the yes camp's organisations;
hollow point: the no camp's. The thin lines are their 90 % intervals. Rows are
sorted by gap, largest first; thin rows go to the bottom, in grey, still
sorted; an outlet with no pair in either camp is listed last with "—". At the
right: gap [90 % interval] and scored pairs yes / no.
""")

code("""
def figure2(vid):
    c = cells(vid)
    rows = []
    for o in ORDER:
        y, n = c.loc[(o, "yes")], c.loc[(o, "no")]
        empty = y["n_pairs"] == 0 and n["n_pairs"] == 0
        rows.append((o, y, n, bool(y["thin"]), empty))
    gap = lambda r: r[1]["gap"] if np.isfinite(r[1]["gap"]) else -np.inf
    rows = (sorted([r for r in rows if not r[3]], key=gap, reverse=True)
            + sorted([r for r in rows if r[3] and not r[4]], key=gap, reverse=True)
            + [r for r in rows if r[4]])
    fig, ax = plt.subplots(figsize=(10, 0.36 * len(rows) + 1.6))
    for i, (o, y, n, thin, empty) in enumerate(rows):
        cy = "#aaaaaa" if thin else CAMP_COLOUR["yes"]
        cn = "#aaaaaa" if thin else CAMP_COLOUR["no"]
        if np.isfinite(y["net"]) and np.isfinite(n["net"]):
            ax.plot([y["net"], n["net"]], [i, i], color="#bbbbbb" if thin else "#666666", lw=1.2, zorder=1)
        for r, col, dy, filled in ((y, cy, -0.13, True), (n, cn, 0.13, False)):
            if not np.isfinite(r["net"]):
                continue
            ax.plot([r["net_lo"], r["net_hi"]], [i + dy, i + dy], color=col, lw=0.8, zorder=2)
            ax.scatter(r["net"], i, s=36, zorder=3, linewidths=1.4, edgecolors=col,
                       facecolors=col if filled else "white")
        if empty:
            right = "—"
        else:
            g = (f"{y['gap']:+.2f} [{y['gap_lo']:+.2f}, {y['gap_hi']:+.2f}]"
                 if np.isfinite(y["gap"]) else "gap —")
            right = f"{g}   n {y['n_scored']} / {n['n_scored']}"
        ax.text(1.08, i, right, va="center", fontsize=7.5,
                color="#888888" if thin or empty else "#191919")
    ax.axvline(0, color="#191919", lw=0.7)
    ax.set_xlim(-1.05, 1.05)
    ax.set_ylim(len(rows) - 0.5, -0.5)
    ax.set_yticks(range(len(rows)), [name(r[0]) for r in rows])
    for lab, r in zip(ax.get_yticklabels(), rows):
        lab.set_color("#888888" if r[3] else "#191919")
    ax.set_xlabel("net tone = share favourable − share unfavourable")
    ax.text(1.08, -0.9, "gap [90 % interval]   n yes / no", fontsize=7.5, color="#444444")
    ax.legend(handles=[
        Line2D([], [], marker="o", ls="", color=CAMP_COLOUR["yes"], label="yes camp's organisations"),
        Line2D([], [], marker="o", ls="", markerfacecolor="white", color=CAMP_COLOUR["no"],
               label="no camp's organisations"),
        Line2D([], [], marker="o", ls="", color="#aaaaaa", label=f"thin: a camp under {THIN} scored pairs"),
    ], loc="lower left", bbox_to_anchor=(0, 1.0), ncol=3, frameon=False, fontsize=7.5)
    ax.set_title(f"Net tone towards each camp's organisations: {vote_label(vid)}\\n{EXPLORATORY}",
                 loc="left", fontsize=10, pad=22)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    caption(fig, vid)
    plt.show()

figure2("pooled")
""")

code("""
for v in VOTES:
    figure2(v["vote_id"])
""")

md("""
## Figure 3 — overview: gap, outlet × vote

Colour is the gap net(yes) − net(no), capped at ±1. Green: the yes camp's
organisations are depicted more favourably than the no camp's; purple: the
reverse. Blank with "·": thin. Hatched: the 90 % interval contains 0. The last
column pools the 13 votes. The strip on top gives the result: a camp that
wins may be depicted more favourably, so read across rows within a column
before reading along a row.
""")

code("""
cols = [v["vote_id"] for v in VOTES] + ["pooled"]
xpos = {vid: k + (0.6 if vid == "pooled" else 0) for k, vid in enumerate(cols)}
fig, ax = plt.subplots(figsize=(13, 7.8))
for vid in cols:
    c = cells(vid)
    x = xpos[vid]
    for i, o in enumerate(ORDER):
        r = c.loc[(o, "yes")]
        if r["thin"] or not np.isfinite(r["gap"]):
            ax.add_patch(Rectangle((x - 0.5, i - 0.5), 1, 1, facecolor="white", edgecolor="#e0e0e0", lw=0.5))
            ax.text(x, i, "·", ha="center", va="center", fontsize=10, color="#888888")
            continue
        g = float(np.clip(r["gap"], -1, 1))
        ax.add_patch(Rectangle((x - 0.5, i - 0.5), 1, 1, facecolor=DIV(NORM(g)), edgecolor="white", lw=0.5))
        if r["gap_lo"] <= 0 <= r["gap_hi"]:
            ax.add_patch(Rectangle((x - 0.5, i - 0.5), 1, 1, fill=False, hatch="///",
                                   edgecolor="#777777", lw=0))
        ax.text(x, i, f"{r['gap']:+.2f}", ha="center", va="center", fontsize=7.5,
                color="white" if abs(g) > 0.6 else "#191919")
    if vid != "pooled":
        acc = VOTE[vid]["accepted"]
        ax.add_patch(Rectangle((x - 0.5, -1.9), 1, 0.9, facecolor="#444444" if acc else "white",
                               edgecolor="#444444", lw=0.8))
        ax.text(x, -1.45, "accepted" if acc else "rejected", ha="center", va="center", fontsize=6.5,
                color="white" if acc else "#191919")
n_de = sum(LANG[o] == "de" for o in ORDER)
ax.axhline(n_de - 0.5, color="#191919", lw=1.2, xmax=(len(cols) - 1) / (len(cols) + 0.6))
ax.set_xlim(-0.5, xpos["pooled"] + 0.5)
ax.set_ylim(len(ORDER) - 0.5, -2.0)
ax.set_yticks(range(len(ORDER)), [name(o) for o in ORDER])
ax.set_xticks([xpos[v] for v in cols],
              [vote_label(v, short=True) for v in cols[:-1]] + ["pooled\\n(13 votes)"],
              rotation=40, ha="right", rotation_mode="anchor", fontsize=7.5)
for s in ax.spines.values():
    s.set_visible(False)
ax.tick_params(length=0)
sm = plt.cm.ScalarMappable(cmap=DIV, norm=NORM)
cb = fig.colorbar(sm, ax=ax, shrink=0.6, pad=0.01)
cb.set_label("gap = net(yes camp) − net(no camp), capped at ±1")
cb.outline.set_visible(False)
ax.set_title(f"Gap in depiction between the yes and no camps' organisations, outlet × vote\\n{EXPLORATORY}",
             loc="left", fontsize=10)
fig.text(0.01, 0.005, f"{SLICE}. Blank ·: a camp under {THIN} scored pairs. Hatched: 90 % interval "
         f"contains 0. {POOL_NOTE}", fontsize=7.5, color="#444444")
fig.tight_layout(rect=(0, 0.02, 1, 1))
plt.show()
""")

md("""
## Pooled numbers

The pooled cells behind the last column of figure 3 and the pooled figures 1
and 2.
""")

code("""
p = cells("pooled").reset_index()
w = p[p["camp"].isin(["yes", "no"])].pivot(index="outlet", columns="camp",
                                           values=["n_scored", "n_articles", "net"])
w.columns = [f"{a}_{b}" for a, b in w.columns]
w = w.astype({c: int for c in w.columns if c.startswith("n_")})
g = p[p["camp"] == "yes"].set_index("outlet")[["gap", "gap_lo", "gap_hi", "thin"]]
print(w.join(g).loc[ORDER].round(3).to_string())
""")

md("""
## Check 5 — one cell recomputed by hand

A vote × outlet cell that is not thin is drawn with seed 0. Its `net` for each
camp and its `gap` are recomputed here directly from
`data/interim/depiction/pairs.parquet` (gitignored; scores and metadata, no
text), with the filters written in the manifest, and compared with the table.
Only numbers are printed.
""")

code("""
PAIRS = Path("../data/interim/depiction/pairs.parquet")
sha = hashlib.sha256(PAIRS.read_bytes()).hexdigest()
print("pairs.parquet sha256 matches the manifest:", sha == meta["inputs"]["pairs_sha256"])

cand = (prof[(prof["vote_id"] != "pooled") & ~prof["thin"]]
        .drop_duplicates(["vote_id", "outlet"])[["vote_id", "outlet"]]
        .sort_values(["vote_id", "outlet"]).to_numpy())
vid, outlet = cand[np.random.default_rng(0).integers(len(cand))]
print(f"cell drawn: vote {vid} ({vote_label(vid)}), {outlet}")

f = meta["filters"]
raw = pd.read_parquet(PAIRS, columns=["condition", "replicate", "kind", "camp", "vote_id",
                                      "medium_code", "overall"])
raw = raw[(raw["condition"] == f["condition"]) & (raw["replicate"] == f["replicate"])
          & (raw["kind"] == f["kind"]) & raw["camp"].isin(f["camp"])
          & (raw["vote_id"] == vid) & raw["medium_code"].isin(meta["outlet_codes"][outlet])]
by_hand = {}
for camp in ("yes", "no"):
    s = raw.loc[raw["camp"] == camp, "overall"].dropna()
    by_hand[camp] = ((s > 0).sum() - (s < 0).sum()) / len(s)
    print(f"  {camp}: {len(s)} scored, {(s > 0).sum()} favourable, {(s < 0).sum()} unfavourable"
          f" -> net {by_hand[camp]:+.6f}")
by_hand["gap"] = by_hand["yes"] - by_hand["no"]
c = cells(vid)
table = {"yes": c.loc[(outlet, "yes"), "net"], "no": c.loc[(outlet, "no"), "net"],
         "gap": c.loc[(outlet, "yes"), "gap"]}
for k in ("yes", "no", "gap"):
    print(f"  {k:>3}: by hand {by_hand[k]:+.6f} | table {table[k]:+.6f} | "
          f"match {bool(np.isclose(by_hand[k], table[k], rtol=0, atol=1e-12))}")
assert all(np.isclose(by_hand[k], table[k], rtol=0, atol=1e-12) for k in by_hand), "check 5 failed"
print("check 5 passed")
""")

md("""
## What these figures cannot answer

- **The scores are not validated against readers.** `overall` is three
  models' judgement, and they do not agree well enough (α below 0.667). A
  reader may see the same article differently.
- **Language and owner are collinear on the French side.** 4 of the 6
  French-language outlets are Tamedia (`docs/outlets.md`), so a German–French
  difference cannot be told apart from an owner difference. The partisan
  weeklies (Weltwoche, WOZ) are German only.
- **A gap within one vote may reflect which organisations each outlet
  quotes, not only how it treats them.** Two outlets that quote different
  members of the same camp can show different gaps with the same treatment
  of each organisation.
- And from § 1: a gap is not the outlet's position on the vote, and not
  evidence of intent, influence or contagion.
""")

nb["cells"] = C
nb["metadata"]["kernelspec"] = {
    "name": "python3", "display_name": "Python 3", "language": "python"
}  # fmt: skip
path = REPO_ROOT / "notebooks" / "05_depiction_by_camp.ipynb"
nbf.write(nb, path)
print(f"wrote {path.relative_to(REPO_ROOT)}")
subprocess.run(
    [str(REPO_ROOT / ".venv" / "bin" / "jupyter"), "nbconvert", "--to", "notebook",
     "--execute", "--inplace", str(path)],
    check=True,
)  # fmt: skip
print(f"executed {path.relative_to(REPO_ROOT)}")
