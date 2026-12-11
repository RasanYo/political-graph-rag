"""Build and execute notebooks/06_vote_stance.ipynb.

    .venv/bin/python scripts/make_vote_stance_notebook.py

Spec: docs/vote_stance_spec.md § 7. The notebook reads only data/out/ files
written by scripts/28_vote_axes.py and 30_vote_stance_indices.py: labels,
counts and indices, never article text, an evidence quote or a model reason.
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
# The push of each outlet's coverage on the 2021 votes — B and B*

For each outlet and each of the 13 federal proposals voted in 2021: read
article by article, did its coverage push a reader toward **yes** or toward
**no**? Projected on the vote's axes: did that push favour the left's
position (left–right B\\*), and on which themes (thematic B\\*)?

Spec: `docs/vote_stance_spec.md`. Codebook: `docs/vote_stance_codebook.md`.
Numbers: `scripts/28_vote_axes.py`, `scripts/29_article_stance.py`,
`scripts/30_vote_stance_indices.py`. This notebook reads only `data/out/`.

**What B is.** Each (article, vote) pair is labelled pro, con, mixed,
neutral or no_argument by three LLMs from three labs; the majority label is
kept. B = (pro − con) / (pro + con + 2 × (neutral + mixed)), over an
outlet's articles on one vote; no_argument and split pairs are left out.
B\\* = B × the vote's axis value (+1: a yes moves policy toward the left's
position or the axis's positive pole).

**What B is not.** It describes the coverage. It is not the outlet's voting
recommendation, its intent, or any influence on readers or other outlets.
Titles say "push of the coverage", never "the outlet supports". Agreement
between three models is not accuracy: no human labels were made in this run.
""")

code("""
import json
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from IPython.display import Markdown, display

from mediapos.config import DATA_OUT

REPORT = json.loads((DATA_OUT / "vote_stance.json").read_text())
IDX = pd.read_parquet(DATA_OUT / "vote_stance_indices.parquet")
LABELS = pd.read_parquet(DATA_OUT / "article_stance_labels.parquet")
PERIOD = pd.read_csv(DATA_OUT / "vote_stance_period.csv")
AXES = pd.read_csv(DATA_OUT / "vote_axes.csv", dtype={"vote_id": str})
CHK = REPORT["checks"]
VOTES = {v["vote_id"]: v for v in REPORT["votes"]}
ORDER = [v["vote_id"] for v in REPORT["votes"]]
GATE = REPORT["gate"]  # language -> "result" | "exploratory"
THEMATIC = ["welfare", "environment", "eu_openness", "migration", "economy"]
OUTLETS = (IDX[["outlet", "language"]].drop_duplicates()
           .sort_values(["language", "outlet"]).reset_index(drop=True))
pd.set_option("display.width", 160)


def tag(lang):
    return "result" if GATE[lang] == "result" else "EXPLORATORY"


def n3(x):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:.3f}"


def fmt(x, nd=2):
    return "—" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{x:+.{nd}f}"


print("models:", {s: REPORT["models"][s]["model_id"] for s in REPORT["active"]})
print("stand-in swaps:", REPORT["standin"] or "none")
print("gate:", GATE)
""")

md("""
## 1. The instrument

Every bar was set in the spec before the run (§ 6). The article-agreement gate
decides, per language, whether B is shown as a **result** or as
**exploratory**; that word is in every later title.
""")

code("""
ag, lr, fog = CHK["article_agreement"], CHK["left_right_external"], CHK["fog"]
st, hl, cc = CHK["stability"], CHK["health"], CHK["consensus_coverage"]
rows = []
for lang in ("de", "fr"):
    a = ag[lang]
    rows.append([f"Article agreement, gate ({lang})", "α nominal, 4 classes",
                 f"{n3(a['alpha_4class_nominal'])} [{n3(a['alpha_4class_ci95'][0])}, "
                 f"{n3(a['alpha_4class_ci95'][1])}]", "≥ 0.667 use, ≥ 0.80 reliable",
                 "reliable" if a["reliable"] else ("pass" if a["gate_passes"] else "FAIL")])
for lang in ("de", "fr"):
    a = ag[lang]
    rows.append([f"Article agreement, detail ({lang})", "α nominal 5 labels / α ordinal value",
                 f"{n3(a['alpha_5label_nominal'])} / {n3(a['alpha_value_ordinal'])}",
                 "reported", "—"])
for lang, c in cc["by_language"].items():
    rows.append([f"Consensus coverage ({lang})", "share split + incomplete",
                 f"{n3(c['share_split_incomplete'])}", "> 0.15 flagged",
                 "FLAGGED" if c["flagged"] else "ok"])
va = CHK["vote_axis_agreement"]
rows.append(["Vote-axis agreement", "unanimous / majority / split, left_right",
             f"{va['left_right']['unanimous']} / {va['left_right']['majority']} / "
             f"{va['left_right']['split']}", "reported", "—"])
rows.append(["Left–right external check", f"agreement with party rule, n = {lr['n']}",
             f"{n3(lr['share'])} ({lr['agree']}/{lr['n']})", "≥ 0.80",
             "pass" if lr["passes"] else "FAIL"])
for lang in ("de", "fr"):
    f = fog[lang]
    rows.append([f"fög check ({lang})", f"Spearman ρ, pooled B vs mediaton, n = {f['n']}",
                 f"ρ = {f['rho']:+.3f}, exact p = {n3(f['p_exact_two_sided'])}",
                 "reported, not a gate", "—"])
for s in REPORT["active"]:
    rows.append([f"Stability ({s})", f"identical label, replicate 1, n = {st[s]['n_compared']}",
                 f"{n3(st[s]['share_identical'])}", "< 0.90 flagged",
                 "FLAGGED" if st[s]["flagged"] else "ok"])
for s in REPORT["active"]:
    h = hl[s]
    rows.append([f"Health ({s})", "invalid rate / evidence-failure rate",
                 f"{n3(h['invalid_rate'])} / {n3(h['quote_fail_rate'])}",
                 "invalid > 0.10 replaced; evidence > 0.10 flagged",
                 ("OVER BAR" if h["invalid_over_bar"] else "ok") + " / " +
                 ("FLAGGED" if h["quote_fail_flagged"] else "ok")])
instrument = pd.DataFrame(rows, columns=["check", "measure", "value", "bar", "verdict"])
display(instrument.style.hide(axis="index"))
print("B is shown as:", {k: tag(k) for k in GATE})
""")

md("""
## 2. The 13 votes

Axis values are the majority of three models (`unanimous` or `majority`);
`split` means no two models agreed, and the axis is left out. `n/a`: the
proposal's main content does not concern the axis. The party rule (+1: SP and
Greens yes, SVP no; −1 the reverse; else 0) checks the left–right value; it
never set it.
""")

code("""
def axis_cell(v, a):
    val, status = v["axes"][a], v["axes_status"][a]
    val = "split" if status == "split" else ("n/a" if val in (None, "n/a") or
                                             (isinstance(val, float) and np.isnan(val)) else val)
    return f"{val} ({status[0]})"


tbl = pd.DataFrame([{
    "vote": v["vote_id"], "date": v["date"], "title": v["title_en"],
    "result": "accepted" if v["accepted"] else "rejected",
    "yes %": round(v["yes_share"], 1) if v["yes_share"] is not None else None,
    **{a: axis_cell(v, a) for a in ["left_right", *THEMATIC]},
    "party rule": v["party_rule"],
} for v in REPORT["votes"]])
display(tbl.style.hide(axis="index"))
print("status: (u) unanimous, (m) majority, (s) split")
""")

md("""
## 3. Vote by vote

For each vote: B per outlet with its 90 % bootstrap interval (articles
resampled within the cell, 2,000 draws, seed 0). Hollow dots are **thin**
cells (fewer than 5 counted articles; provisional threshold, spec § 11); "—"
marks an outlet with no counted article on the vote. Then the counts and the
B\\* of the axes that apply.
""")

code("""
def vote_title(vid):
    v = VOTES[vid]
    res = "accepted" if v["accepted"] else "rejected"
    return f"{v['title_en']} — {v['date']}, {res}"


def dot_plot(vid):
    cells = IDX[IDX["vote_id"] == vid].merge(OUTLETS.reset_index(), on=["outlet", "language"])
    cells = cells.sort_values("index", ascending=False)
    fig, ax = plt.subplots(figsize=(7.5, 5.2))
    y = np.arange(len(cells))
    for yi, r in zip(y, cells.itertuples()):
        col = "#2b6cb0" if r.language == "de" else "#c05621"
        if pd.isna(r.b):
            ax.text(0, yi, "—", ha="center", va="center", color="#666")
            continue
        ax.plot([r.b_lo, r.b_hi], [yi, yi], color=col, lw=1.4)
        ax.plot(r.b, yi, "o", ms=7, color=col, mfc="white" if r.thin else col, mew=1.5)
    ax.axvline(0, color="#999", lw=0.8)
    ax.set_yticks(y)
    ax.set_yticklabels([f"{r.outlet} ({r.language}, n={r.n_counted})" for r in cells.itertuples()],
                       fontsize=8)
    ax.set_xlim(-1.05, 1.05)
    ax.set_xlabel("B: push of the coverage   (−1 toward no … +1 toward yes)")
    langs = sorted(set(cells["language"]))
    ax.set_title(f"Push of the coverage — {VOTES[vid]['title_en']}\\n"
                 + " · ".join(f"{l}: {tag(l)}" for l in langs), fontsize=10)
    fig.tight_layout()
    plt.show()


def vote_table(vid):
    v = VOTES[vid]
    axes = [a for a in THEMATIC if v["axes_status"][a] != "split"
            and v["axes"][a] not in (None, "n/a") and not (isinstance(v["axes"][a], float)
                                                           and np.isnan(v["axes"][a]))]
    cells = IDX[IDX["vote_id"] == vid].merge(OUTLETS.reset_index(), on=["outlet", "language"])
    t = cells.sort_values("index")[["outlet", "language", "n_counted", "n_pro", "n_con",
                                    "n_mixed", "n_neutral", "n_noarg", "n_split", "b",
                                    "bstar_lr", *[f"bstar_{a}" for a in axes]]].copy()
    t["thin"] = cells.sort_values("index")["thin"].map({True: "thin", False: ""}).values
    for c in ["b", "bstar_lr", *[f"bstar_{a}" for a in axes]]:
        t[c] = t[c].map(fmt)
    display(t.style.hide(axis="index"))


def section(vid):
    v = VOTES[vid]
    ax = ", ".join(f"{a} {axis_cell(v, a)}" for a in ["left_right", *THEMATIC])
    display(Markdown(f"### {v['vote_id']} · {vote_title(vid)}\\n\\n"
                     f"Type: {v['type']}. Axes: {ax}. Party rule: {v['party_rule']:+d}."))
    dot_plot(vid)
    vote_table(vid)
""")

for k in range(13):
    code(f"section(ORDER[{k}])")

md("""
## 4. Across votes

Left–right B\\* per outlet and vote: positive when the coverage pushed toward
the left's position on that vote. Thin cells are shown hatched and left out
of the period mean. **13 votes, descriptive**: a mean over so few votes is
not an estimate of a stable outlet position.
""")

code("""
rows_order = [f"{r.outlet} ({r.language})" for r in OUTLETS.itertuples()]
lab = IDX.assign(row=IDX["outlet"] + " (" + IDX["language"] + ")")
hm = lab.pivot(index="row", columns="vote_id", values="bstar_lr").reindex(index=rows_order, columns=ORDER)
thin = lab.pivot(index="row", columns="vote_id", values="thin").reindex(index=rows_order, columns=ORDER)
fig, ax = plt.subplots(figsize=(11, 6.5))
m = np.ma.masked_invalid(hm.to_numpy(dtype=float))
im = ax.imshow(m, cmap="PuOr_r", vmin=-1, vmax=1, aspect="auto")
for i in range(hm.shape[0]):
    for j in range(hm.shape[1]):
        val = hm.iat[i, j]
        if pd.isna(val):
            ax.text(j, i, "—", ha="center", va="center", fontsize=7, color="#777")
            continue
        if bool(thin.iat[i, j]):
            ax.add_patch(plt.Rectangle((j - .5, i - .5), 1, 1, fill=False, hatch="///",
                                       edgecolor="#888", lw=0))
        ax.text(j, i, f"{val:+.2f}", ha="center", va="center", fontsize=7,
                color="white" if abs(val) > 0.55 else "black")
ax.set_xticks(range(len(ORDER)))
ax.set_xticklabels([f"{v}\\n{VOTES[v]['title_en'][:18]}" for v in ORDER], fontsize=6.5,
                   rotation=60, ha="right")
ax.set_yticks(range(hm.shape[0]))
ax.set_yticklabels(hm.index, fontsize=8)
fig.colorbar(im, ax=ax, shrink=0.7, label="left–right B* (+: toward the left's position)")
ax.set_title("Left–right push of the coverage, outlet × vote — 13 votes, descriptive · "
             + " · ".join(f"{l}: {tag(l)}" for l in ("de", "fr")), fontsize=10)
fig.tight_layout()
plt.show()
""")

code("""
cols = ["outlet", "language", "mean_bstar_lr", "n_votes_lr"]
for a in THEMATIC:
    cols += [f"mean_bstar_{a}", f"n_votes_{a}"]
p = PERIOD[cols + ["n_cells_not_thin", "n_articles"]].sort_values(["language", "mean_bstar_lr"])
p = p.copy()
for c in [c for c in p.columns if c.startswith("mean_")]:
    p[c] = p[c].map(fmt)
display(Markdown("**Period means of B\\\\* over the 13 votes, not-thin cells only — "
                 "descriptive, `n_votes` alongside.** " +
                 " · ".join(f"{l}: {tag(l)}" for l in ("de", "fr"))))
display(p.style.hide(axis="index"))
""")

md("""
## 5. Hand check

B for three cells recomputed by hand from `article_stance_labels.parquet`
(counting the kept labels directly) and asserted equal to the indices file.
""")

code("""
picked = (IDX[IDX["n_counted"] >= 5].sort_values(["n_counted", "outlet", "vote_id"])
          .iloc[[0, len(IDX[IDX["n_counted"] >= 5]) // 2, -1]])
for r in picked.itertuples():
    lab = LABELS[(LABELS["outlet"] == r.outlet) & (LABELS["vote_id"] == r.vote_id)]["label"]
    pro, con = int((lab == "pro").sum()), int((lab == "con").sum())
    zero = int(lab.isin(["neutral", "mixed"]).sum())
    b = (pro - con) / (pro + con + 2 * zero)
    assert abs(b - r.b) < 1e-12, (r.outlet, r.vote_id, b, r.b)
    print(f"{r.outlet} / {r.vote_id}: pro {pro}, con {con}, neutral+mixed {zero} -> "
          f"B = ({pro} - {con}) / ({pro} + {con} + 2×{zero}) = {b:+.4f} = indices {r.b:+.4f}")
print("hand check: 3 of 3 cells equal")
""")

md("""
## Limits (spec § 10)

- **No human labels.** Validity is unmeasured; three agreeing models are not
  shown to be right, and they can share a bias.
- **The models may know the 2021 votes,** the parties' positions and the
  outlets. For the axes, this weakens the independence of the party-rule check.
- **The thematic axes have no external check;** their coding is a coding choice.
- **13 votes; many cells are thin,** especially the weeklies (WOZ 59,
  Weltwoche 51 articles over the year).
- **The corpus inherits the vote filter's recall (0.849);** syndicated Tamedia
  copies count once per outlet, not de-duplicated.
- **71 article ids have two rows in the corpus,** 60 with different bodies; the
  first row is used, as in the NER run.
- **Language and region:** each outlet has one language; a gap between a de and
  a fr outlet can be region, not editorial line.
- **B is the push of the coverage,** not the outlet's recommendation, intent,
  or influence on readers or other outlets.
""")

nb["cells"] = C
nb["metadata"]["kernelspec"] = {
    "name": "python3",
    "display_name": "Python 3",
    "language": "python",
}
path = REPO_ROOT / "notebooks" / "06_vote_stance.ipynb"
nbf.write(nb, path)
print(f"wrote {path.relative_to(REPO_ROOT)}")
subprocess.run(
    [
        str(REPO_ROOT / ".venv" / "bin" / "jupyter"),
        "nbconvert",
        "--to",
        "notebook",
        "--execute",
        "--inplace",
        str(path),
    ],
    check=True,
)
print(f"executed {path.relative_to(REPO_ROOT)}")
