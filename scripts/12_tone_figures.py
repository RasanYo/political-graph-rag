"""Render the tone figures for the report (spec § 6.3), with no quotes.

    .venv/bin/python scripts/12_tone_figures.py [--out data/interim/figures]

Reads the same parquet and JSON files as the local page and computes V1 and
V2 with the same code (`mediapos.tone_viz`), so the report and the page show
the same numbers. Deterministic: every bootstrap uses mediapos.config.SEED and
the scatter jitter has its own fixed seed.

Figures:
- tone_instrument.png: alpha values, unmasked vs masked scatter, delta by
  camp, per-model invalid and n/a rates;
- tone_v1_map.png: outlet x camp map, unmasked median;
- tone_v1_map_masked.png: the same, masked;
- tone_v2_visibility.png: visibility vs depiction.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap, TwoSlopeNorm  # noqa: E402
from matplotlib.patches import Rectangle  # noqa: E402

from mediapos.config import DATA_INTERIM, DATA_REVIEW, SEED  # noqa: E402
from mediapos.tone_llm import codebook_text, sha256  # noqa: E402
from mediapos.tone_viz import (  # noqa: E402
    PUBLISHER,
    PUBLISHER_ORDER,
    colour_limit,
    v1_cells,
    v2_points,
)

POS, NEG, MID = "#257de0", "#ec4647", "#efefef"
CAMP_COLOUR = {"yes": "#f47230", "no": "#257de0"}
OTHER = "#9c9c9c"
CMAP = LinearSegmentedColormap.from_list("div", [NEG, MID, POS])
MARKERS = dict(zip(PUBLISHER_ORDER, "osD^P*", strict=True))
plt.rcParams.update({"font.size": 9, "axes.spines.top": False,
                     "axes.spines.right": False, "savefig.dpi": 200})  # fmt: skip


def load() -> tuple[pd.DataFrame, dict, pd.DataFrame, pd.Series, pd.DataFrame]:
    sha = sha256(codebook_text())
    pairs = pd.read_parquet(DATA_INTERIM / "a631_tone_llm_pairs.parquet")
    pairs = pairs[(pairs["codebook_sha"] == sha) & (pairs["replicate"] == 0)]
    camps = pd.read_csv(DATA_REVIEW / "a631_camps.csv").set_index("entity")["camp"]
    pairs = pairs.assign(camp=pairs["entity"].map(camps).fillna("none"))
    diag = json.loads((DATA_INTERIM / "a631_tone_llm_diagnostics.json").read_text())
    inputs = DATA_INTERIM / "remote_inputs"
    mentions = pd.read_parquet(inputs / "mentions.parquet")
    articles = pd.read_parquet(inputs / "articles.parquet")
    return pairs, diag, mentions, camps, articles


def instrument(pairs: pd.DataFrame, diag: dict, out: Path) -> None:
    fig, ax = plt.subplots(2, 2, figsize=(10, 8))
    # Alpha values.
    a = diag["agreement"]
    labels = ["unmasked", "masked", *a["pairwise_unmasked"]]
    vals = [
        a["unmasked"]["alpha"],
        a["masked"]["alpha"],
        *a["pairwise_unmasked"].values(),
    ]
    errs = [a["unmasked"]["ci95_bootstrap"], a["masked"]["ci95_bootstrap"]]
    y = np.arange(len(labels))[::-1]
    ax[0, 0].barh(y, vals, color=OTHER, height=0.6)
    for i, (lo, hi) in enumerate(errs):
        ax[0, 0].plot([lo, hi], [y[i], y[i]], color="#191919", lw=1.5)
    for t, ls in ((0.667, "--"), (0.80, ":")):
        ax[0, 0].axvline(t, color="#191919", ls=ls, lw=1)
    ax[0, 0].set_yticks(y, labels)
    ax[0, 0].set_xlim(0, 1)
    ax[0, 0].set_title("Krippendorff's α (ordinal); bars at 0.667 and 0.80")
    ends = [hi for _, hi in errs] + vals[len(errs):]
    for yi, v, end in zip(y, vals, ends, strict=True):
        ax[0, 0].text(max(v, end) + 0.01, yi, f"{v:.3f}", va="center")

    # Unmasked vs masked scatter.
    rng = np.random.default_rng(SEED)
    s = pairs.dropna(subset=["u_median", "m_median"])
    jit = lambda n: rng.uniform(-0.15, 0.15, n)  # noqa: E731
    for camp, g in s.groupby("camp"):
        ax[0, 1].scatter(g["u_median"] + jit(len(g)), g["m_median"] + jit(len(g)),
                         s=5, alpha=0.4, color=CAMP_COLOUR.get(camp, OTHER),
                         label=f"{camp} ({len(g)})")  # fmt: skip
    ax[0, 1].plot([-2, 2], [-2, 2], color="#191919", ls="--", lw=0.8)
    ax[0, 1].set(xlabel="unmasked median", ylabel="masked median",
                 title=f"Median per pair, {len(s):,} pairs (jittered ±0.15)")  # fmt: skip
    ax[0, 1].legend(frameon=True, markerscale=3, loc="lower right", fontsize=7)

    # Delta by camp.
    bc = diag["name_effect"]["by_camp"]
    camps = list(bc)
    for i, c in enumerate(camps):
        lo, hi = bc[c]["ci95"]
        ax[1, 0].plot([lo, hi], [i, i], color=CAMP_COLOUR.get(c, OTHER), lw=2)
        ax[1, 0].plot(bc[c]["mean"], i, "o", color=CAMP_COLOUR.get(c, OTHER))
    ax[1, 0].axvline(0, color="#191919", lw=0.8)
    ax[1, 0].set_yticks(range(len(camps)), [f"{c} (n={bc[c]['n']})" for c in camps])
    ax[1, 0].set(xlabel="mean delta_median (unmasked − masked), 95 % bootstrap CI",
                 title="Name effect by camp")  # fmt: skip

    # Health.
    h = diag["health"]
    models = list(h)
    x = np.arange(len(models))
    inv = [h[m]["invalid_rate"] for m in models]
    na = [h[m]["na_rate_of_valid"] for m in models]
    ax[1, 1].bar(x - 0.2, inv, 0.38, color=NEG, label="invalid")
    ax[1, 1].bar(x + 0.2, na, 0.38, color=OTHER, label="n/a (of valid)")
    ax[1, 1].axhline(0.10, color=NEG, ls="--", lw=1)
    ax[1, 1].set_xticks(x, models)
    ax[1, 1].yaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax[1, 1].set_title("Per model, replicate 0 (dashed: 10 % invalid bar)")
    ax[1, 1].legend(frameon=False)
    fig.tight_layout()
    fig.savefig(out / "tone_instrument.png")
    plt.close(fig)


def v1_map(pairs: pd.DataFrame, articles: pd.DataFrame, column: str, limit: float,
           title: str, path: Path) -> None:  # fmt: skip
    cells = v1_cells(pairs, column).set_index(["outlet", "camp"])
    names = articles.groupby("medium_code")["medium_name"].first()
    outlets = sorted(
        names.index, key=lambda o: (PUBLISHER_ORDER.index(PUBLISHER[o]), o)
    )
    camps = ["yes", "no", "neutral"]
    max_n = cells["n_articles"].max()
    norm = TwoSlopeNorm(0, -limit, limit)
    fig, ax = plt.subplots(figsize=(6.4, 0.32 * len(outlets) + 1.2))
    for i, o in enumerate(outlets):
        for j, c in enumerate(camps):
            if (o, c) not in cells.index or not cells.loc[(o, c), "shown"]:
                ax.text(j, i, "—", ha="center", va="center", color=OTHER)
                continue
            d = cells.loc[(o, c)]
            side = 0.25 + 0.6 * np.sqrt(d["n_articles"] / max_n)
            ax.add_patch(Rectangle((j - side / 2, i - side / 2), side, side,
                                   facecolor=CMAP(norm(d["value"])),
                                   hatch="////" if d["hatched"] else None,
                                   edgecolor="#555555" if d["hatched"] else "none",
                                   lw=0))  # fmt: skip
    ax.set_xlim(-0.5, len(camps) - 0.5)
    ax.set_ylim(len(outlets) - 0.5, -0.5)
    ax.set_xticks(range(len(camps)), [f"{c} camp" for c in camps])
    ax.set_yticks(range(len(outlets)),
                  [f"{names[o]} ({PUBLISHER[o]})" for o in outlets])  # fmt: skip
    ax.xaxis.tick_top()
    ax.spines[:].set_visible(False)
    ax.tick_params(length=0)
    sm = plt.cm.ScalarMappable(norm=norm, cmap=CMAP)
    cb = fig.colorbar(sm, ax=ax, shrink=0.5, pad=0.02)
    cb.set_label("outlet − all-outlet mean")
    ax.set_title(title, fontsize=9, pad=24)
    fig.text(0.01, 0.005, "size: articles; hatched: 90 % CI includes 0; —: < 3 articles",
             fontsize=7, color="#666666")  # fmt: skip
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def v2(pairs, mentions, camps, path: Path) -> None:
    pts = v2_points(pairs, mentions, camps, "u_median").dropna()
    fig, ax = plt.subplots(figsize=(6.5, 4.5))
    for pub, g in pts.groupby("publisher"):
        ax.scatter(g["x_yes_share"], g["y_tone_gap"], marker=MARKERS[pub],
                   color="#555555", label=pub, s=36)  # fmt: skip
    for r in pts.itertuples():
        ax.annotate(r.outlet, (r.x_yes_share, r.y_tone_gap), fontsize=7,
                    xytext=(4, 3), textcoords="offset points")  # fmt: skip
    ax.axhline(0, color="#999999", lw=0.8)
    ax.xaxis.set_major_formatter(lambda v, _: f"{v:.0%}")
    ax.set(xlabel="yes camp's share of yes+no mentions (no LLM)",
           ylabel="tone gap: yes − no (centred, unmasked median)",
           title="Visibility vs depiction, per outlet")  # fmt: skip
    ax.legend(frameon=False, fontsize=7)
    fig.tight_layout()
    fig.savefig(path)
    plt.close(fig)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=DATA_INTERIM / "figures")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    pairs, diag, mentions, camps, articles = load()
    limit = colour_limit(v1_cells(pairs, "u_median"))
    tag = (
        " (exploratory: bars failed)" if not diag["go"]["tone_may_weight_graph"] else ""
    )
    instrument(pairs, diag, args.out)
    v1_map(pairs, articles, "u_median", limit, f"Outlet × camp, unmasked median{tag}",
           args.out / "tone_v1_map.png")  # fmt: skip
    v1_map(pairs, articles, "m_median", limit, f"Outlet × camp, masked median{tag}",
           args.out / "tone_v1_map_masked.png")  # fmt: skip
    v2(pairs, mentions, camps, args.out / "tone_v2_visibility.png")
    for p in sorted(args.out.glob("tone_*.png")):
        print(
            f"{p.relative_to(DATA_INTERIM.parent.parent)}  {p.stat().st_size // 1024} KB"
        )
    print(f"colour scale ±{limit}")


if __name__ == "__main__":
    main()
