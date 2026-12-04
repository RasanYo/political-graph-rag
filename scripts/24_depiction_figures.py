"""The depiction figures (docs/depiction_spec.md § 6), with no quote and no text.

    .venv/bin/python scripts/24_depiction_figures.py [--out data/interim/depiction/figures]

Reads data/interim/depiction/{calls,pairs}.parquet and data/out/depiction.json,
all written by scripts/23_depiction.py (phase checks). Deterministic: every
bootstrap uses seed 0, the scatter jitter has its own fixed seed. A language
whose gate failed has every figure marked exploratory.

Figures:
- depiction_instrument.png: alpha per item and language, masked vs unmasked
  index on the sample, delta by camp, health per model;
- depiction_outlet_camp.png: outlet x camp, pooled over the 2021 votes, per
  language; depiction_outlet_camp_votes.png: the same per vote;
- depiction_outlet_items.png: for the yes and no camps, the share of pairs with
  a voice, with others' criticism, with a journalist judgement;
- depiction_roles.png: the outlet x camp index, participants vs third parties.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402

from mediapos.config import DATA_INTERIM, DATA_OUT, REPO_ROOT  # noqa: E402

WORK = DATA_INTERIM / "depiction"
SEED = 0
MIN_ARTICLES = 3  # "—" below (spec § 6, fixed before the figures)
POS, NEG, MID = "#257de0", "#ec4647", "#efefef"
CAMP_COLOUR = {"yes": "#f47230", "no": "#257de0", "neutral": "#9c9c9c", "none": "#cfcfcf"}
CMAP = LinearSegmentedColormap.from_list("div", [NEG, MID, POS])
plt.rcParams.update({"font.size": 8, "axes.spines.top": False,
                     "axes.spines.right": False, "savefig.dpi": 200})  # fmt: skip


def d23():
    spec = importlib.util.spec_from_file_location("d23", REPO_ROOT / "scripts" / "23_depiction.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def tag(rep: dict, lang: str) -> str:
    return "" if rep["gate"]["by_language"][lang]["alpha_index"] >= rep["gate"]["bar_use"] else " — EXPLORATORY (gate failed)"


def instrument(rep: dict, pairs: pd.DataFrame, out: Path) -> None:
    fig, ax = plt.subplots(2, 2, figsize=(10, 7.5))
    ia = rep["item_alpha"]
    names = list(ia)
    x = np.arange(len(names))
    for k, lang in enumerate(("de", "fr")):
        ax[0, 0].bar(x + (k - 0.5) * 0.38, [ia[n][lang] if ia[n][lang] is not None else np.nan for n in names],
                     0.38, label=lang, color=["#555555", "#aaaaaa"][k])  # fmt: skip
    for lang, ls in (("de", "-"), ("fr", "--")):
        a = rep["gate"]["by_language"][lang]["alpha_index"]
        ax[0, 0].axhline(a, color="black", ls=ls, lw=0.8, label=f"index α {lang} = {a:.2f} (kept items)")
        b = rep["gate"]["by_language"][lang]["alpha_index_all_items"]
        ax[0, 0].axhline(b, color="#999999", ls=ls, lw=0.8, label=f"index α {lang} = {b:.2f} (all six items)")
    ax[0, 0].axhline(rep["gate"]["bar_use"], color="red", lw=0.8, label="bar 0.667")
    ax[0, 0].set_xticks(x, names, rotation=40, ha="right")
    ax[0, 0].set_ylabel("Krippendorff α (3 models, masked)")
    ax[0, 0].set_title("Agreement per item")
    ax[0, 0].legend(fontsize=6)

    m = pairs[(pairs["condition"] == "masked") & (pairs["replicate"] == 0)].set_index(["article_id", "entity_id"])["index"]
    u = pairs[pairs["condition"] == "unmasked"].set_index(["article_id", "entity_id"])["index"]
    j = pd.concat([m.rename("m"), u.rename("u")], axis=1, join="inner").dropna()
    rng = np.random.default_rng(1)
    jit = lambda n: rng.uniform(-0.03, 0.03, n)  # noqa: E731
    ax[0, 1].scatter(j["m"] + jit(len(j)), j["u"] + jit(len(j)), s=3, alpha=0.3, color="#333333")
    ax[0, 1].plot([-1, 1], [-1, 1], color="red", lw=0.8)
    ax[0, 1].set_xlabel("masked index (median of 3)")
    ax[0, 1].set_ylabel("unmasked index")
    ax[0, 1].set_title(f"Name effect: {len(j):,} sample pairs, index changes in "
                       f"{rep['name_effect']['share_index_changes']:.0%}")  # fmt: skip

    bc = rep["name_effect"]["by_camp"]
    camps = [c for c in ("yes", "no", "neutral", "none") if c in bc]
    for i, c in enumerate(camps):
        lo, hi = bc[c]["ci95"]
        ax[1, 0].errorbar(i, bc[c]["mean"], yerr=[[bc[c]["mean"] - lo], [hi - bc[c]["mean"]]],
                          fmt="o", color=CAMP_COLOUR[c], capsize=3)  # fmt: skip
        ax[1, 0].text(i, hi, f" n={bc[c]['n']}", fontsize=6, va="bottom", ha="center")
    ax[1, 0].axhline(0, color="black", lw=0.6)
    ax[1, 0].set_xticks(range(len(camps)), camps)
    ax[1, 0].set_ylabel("unmasked − masked index (95 % CI)")
    ax[1, 0].set_title("Name effect by camp")

    h = rep["health"]
    models = list(h)
    w = 0.25
    for k, (key, label) in enumerate((("invalid_rate", "invalid calls"), ("voided_rate", "quote-voided items"),
                                      ("passing_share", "passing"))):  # fmt: skip
        ax[1, 1].bar(np.arange(len(models)) + (k - 1) * w, [h[mm][key] for mm in models], w, label=label)
    ax[1, 1].axhline(0.10, color="red", lw=0.8)
    ax[1, 1].set_xticks(range(len(models)), [f"{mm}\n{rep['models'][mm].split('/')[-1]}" for mm in models])
    ax[1, 1].set_title("Health per model (all calls)")
    ax[1, 1].legend(fontsize=6)
    fig.suptitle("Depiction 2021 — instrument (masked score; Mistral replaced by GPT-6 Luna after P2)\n"
                 f"index = items kept by the agreement rule: {', '.join(rep['gate']['items_kept'])}", fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "depiction_instrument.png")
    plt.close(fig)


def heat(ax, cells: list[dict], outlets: list[str], limit: float, title: str) -> None:
    camps = ["yes", "no"]
    by = {(c["outlet"], c["camp"]): c for c in cells}
    grid = np.full((len(outlets), 2), np.nan)
    for i, o in enumerate(outlets):
        for k, c in enumerate(camps):
            cell = by.get((o, c))
            if cell and cell["articles"] >= MIN_ARTICLES:
                grid[i, k] = cell["diff"]
    ax.imshow(grid, cmap=CMAP, norm=TwoSlopeNorm(0, -limit, limit), aspect="auto")
    for i, o in enumerate(outlets):
        for k, c in enumerate(camps):
            cell = by.get((o, c))
            if not cell or cell["articles"] < MIN_ARTICLES:
                ax.text(k, i, "—", ha="center", va="center", fontsize=7)
                continue
            ci = cell.get("ci90")
            if ci and ci[0] <= 0 <= ci[1]:
                ax.add_patch(plt.Rectangle((k - 0.5, i - 0.5), 1, 1, fill=False, hatch="///",
                                           edgecolor="#777777", lw=0))  # fmt: skip
            ax.text(k, i, f"{cell['diff']:+.2f}\nn={cell['articles']}", ha="center", va="center", fontsize=6)
    ax.set_xticks([0, 1], ["yes camp", "no camp"])
    ax.set_yticks(range(len(outlets)), outlets)
    ax.set_title(title, fontsize=8)


def outlet_camp_figures(rep: dict, pairs: pd.DataFrame, out: Path, mod) -> dict:
    main = pairs[(pairs["condition"] == "masked") & (pairs["replicate"] == 0)]
    pooled = rep["outlet_camp"]
    diffs = np.abs([c["diff"] for c in pooled if c["articles"] >= MIN_ARTICLES])
    # Colour range set once from the pooled distribution, then fixed (spec § 10).
    limit = float(np.ceil(np.percentile(diffs, 95) * 20) / 20) if len(diffs) else 0.5
    fig, ax = plt.subplots(1, 2, figsize=(8, 6))
    for k, lang in enumerate(("de", "fr")):
        cells = [c for c in pooled if c["language"] == lang]
        outlets = sorted({c["outlet"] for c in cells})
        heat(ax[k], cells, outlets, limit, f"{lang}, 2021 votes pooled{tag(rep, lang)}")
    fig.suptitle(f"Outlet's masked index minus all-outlet mean, per camp\n(one article once; "
                 f"hatched: 90 % CI contains 0; — under {MIN_ARTICLES} articles; colour ±{limit})",
                 fontsize=8)  # fmt: skip
    fig.tight_layout()
    fig.savefig(out / "depiction_outlet_camp.png")
    plt.close(fig)

    votes = sorted(main["vote_id"].unique())
    rng = np.random.default_rng(SEED)
    fig, axes = plt.subplots(2, len(votes), figsize=(1.6 * len(votes), 9), squeeze=False)
    for j, v in enumerate(votes):
        cells = mod.outlet_camp(main[main["vote_id"] == v], rng)
        for k, lang in enumerate(("de", "fr")):
            cl = [c for c in cells if c["language"] == lang]
            outlets = sorted(main.loc[main["language"] == lang, "medium_code"].unique())
            heat(axes[k, j], cl, outlets, limit, f"vote {v} {lang}")
            if j:
                axes[k, j].set_yticklabels([])
    fig.suptitle(f"Outlet x camp per 2021 vote (same rule and colour range ±{limit})\n"
                 f"de{tag(rep, 'de') or ': gate passed'} · fr{tag(rep, 'fr') or ': gate passed'}", fontsize=8)
    fig.tight_layout()
    fig.savefig(out / "depiction_outlet_camp_votes.png")
    plt.close(fig)
    return {"colour_limit": limit}


def items_figure(rep: dict, out: Path) -> None:
    prof = pd.DataFrame(rep["item_profiles"])
    # Pool roles: weighted by pairs.
    for col in ("voice", "criticism", "journalist_judgement"):
        prof[f"{col}_n"] = prof[col] * prof["pairs"]
    g = prof.groupby(["language", "outlet", "camp"])[["pairs", "voice_n", "criticism_n", "journalist_judgement_n"]].sum()
    fig, axes = plt.subplots(2, 3, figsize=(12, 7), squeeze=False)
    for r, lang in enumerate(("de", "fr")):
        sub = g.loc[lang] if lang in g.index.get_level_values(0) else None
        if sub is None:
            continue
        outlets = sorted(sub.index.get_level_values(0).unique())
        for c, (col, label) in enumerate((("voice_n", "voice (quoted or interview)"),
                                          ("criticism_n", "others' criticism (criticism or both)"),
                                          ("journalist_judgement_n", "journalist judgement (−1 or 1)"))):  # fmt: skip
            ax = axes[r, c]
            for k, camp in enumerate(("yes", "no")):
                vals = [sub.loc[(o, camp), col] / sub.loc[(o, camp), "pairs"] if (o, camp) in sub.index and
                        sub.loc[(o, camp), "pairs"] >= MIN_ARTICLES else np.nan for o in outlets]  # fmt: skip
                ax.bar(np.arange(len(outlets)) + (k - 0.5) * 0.4, vals, 0.4, color=CAMP_COLOUR[camp], label=f"{camp} camp")
            ax.set_xticks(range(len(outlets)), outlets, rotation=60, fontsize=6)
            ax.set_ylim(0, 1)
            ax.set_title(f"{lang}: {label}{tag(rep, lang)}", fontsize=7)
            if c == 0:
                ax.legend(fontsize=6)
    fig.suptitle("Share of pairs (majority of 3 models, masked) per outlet and camp")
    fig.tight_layout()
    fig.savefig(out / "depiction_outlet_items.png")
    plt.close(fig)


def roles_figure(rep: dict, pairs: pd.DataFrame, out: Path) -> None:
    main = pairs[(pairs["condition"] == "masked") & (pairs["replicate"] == 0) & pairs["camp"].isin(["yes", "no"])]
    main = main.dropna(subset=["index"])
    fig, axes = plt.subplots(2, 2, figsize=(10, 7), squeeze=False)
    for r, lang in enumerate(("de", "fr")):
        for c, role in enumerate(("participant", "third_party")):
            ax = axes[r, c]
            sub = main[(main["language"] == lang) & (main["role"] == role)]
            art = sub.groupby(["medium_code", "camp", "article_id"])["index"].mean().reset_index()
            outlets = sorted(main.loc[main["language"] == lang, "medium_code"].unique())
            for k, camp in enumerate(("yes", "no")):
                a = art[art["camp"] == camp]
                means = [a.loc[a["medium_code"] == o, "index"].mean() if (a["medium_code"] == o).sum() >= MIN_ARTICLES
                         else np.nan for o in outlets]  # fmt: skip
                ax.bar(np.arange(len(outlets)) + (k - 0.5) * 0.4, means, 0.4, color=CAMP_COLOUR[camp], label=f"{camp} camp")
            ax.axhline(0, color="black", lw=0.6)
            ax.set_xticks(range(len(outlets)), outlets, rotation=60, fontsize=6)
            ax.set_title(f"{lang}, {role}s{tag(rep, lang)}", fontsize=7)
            ax.set_ylabel("mean masked index (one article once)")
            if r == c == 0:
                ax.legend(fontsize=6)
    fig.suptitle("Participants vs third parties (NER role)")
    fig.tight_layout()
    fig.savefig(out / "depiction_roles.png")
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(WORK / "figures"))
    out = Path(ap.parse_args().out)
    out.mkdir(parents=True, exist_ok=True)
    rep = json.loads((DATA_OUT / "depiction.json").read_text())
    pairs = pd.read_parquet(WORK / "pairs.parquet")
    mod = d23()
    instrument(rep, pairs, out)
    meta = outlet_camp_figures(rep, pairs, out, mod)
    items_figure(rep, out)
    roles_figure(rep, pairs, out)
    (out / "figures.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(f"figures in {out} ({meta})")


if __name__ == "__main__":
    main()
