"""The numbers behind the tone figures (spec § 6), shared by the local page
(scripts/11_serve_tone_viz.py) and the report figures (scripts/12_tone_figures.py),
so both show exactly the same values.

V1 cell = outlet score for a camp minus the all-outlet mean for that camp.
Outlet score for a camp = mean over the outlet's articles of the per-article
mean of pair scores for entities in that camp; one article counts once. The
90 % interval resamples the outlet's articles (seeded), holding the all-outlet
mean fixed. A cell with fewer than MIN_ARTICLES articles is not shown.

V2: x = the yes camp's share of mentions among yes and no mentions (mentions
only, no LLM); y = centred tone toward yes minus centred tone toward no.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from .config import SEED

# 2020 owners, for grouping rows only.
PUBLISHER = {
    "TA": "Tamedia", "TAS": "Tamedia", "BAZ": "Tamedia", "BZ": "Tamedia",
    "BU": "Tamedia", "NNBE": "Tamedia", "NNBS": "Tamedia", "NNBU": "Tamedia",
    "NNTA": "Tamedia", "ZWA": "Tamedia", "ZWAO": "Tamedia",
    "NZZ": "NZZ", "NZZO": "NZZ", "NZZS": "NZZ",
    "AZM": "CH Media", "LUZ": "CH Media", "SGT": "CH Media", "SGTO": "CH Media",
    "BLI": "Ringier", "BLIO": "Ringier",
    "SRF": "SRG SSR",
    "WOZ": "independent", "WEW": "independent",
}  # fmt: skip
PUBLISHER_ORDER = ["Tamedia", "NZZ", "CH Media", "Ringier", "SRG SSR", "independent"]
CAMPS = ("yes", "no", "neutral")
MIN_ARTICLES = 3  # open point of the spec: set once here, not tuned per figure
N_BOOT = 1000
SCORES = ("median", "mean")


def score_column(prefix: str, score: str) -> str:
    """`u`/`m` + median/mean/a model slot -> the pairs column."""
    return f"{prefix}_{score}"


def article_scores(pairs: pd.DataFrame, column: str) -> pd.DataFrame:
    """One row per (article, camp): mean of the pair scores in that camp."""
    d = pairs.dropna(subset=[column])
    d = d[d["camp"].isin(CAMPS)]
    return (
        d.groupby(["medium_code", "article_id", "camp"])[column]
        .mean()
        .rename("score")
        .reset_index()
    )


def v1_cells(pairs: pd.DataFrame, column: str, seed: int = SEED) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    art = article_scores(pairs, column)
    outlet = art.groupby(["medium_code", "camp"])["score"].agg(["mean", "size"])
    camp_mean = outlet["mean"].groupby("camp").mean()
    rows = []
    for (code, camp), g in art.groupby(["medium_code", "camp"]):
        x = g["score"].to_numpy()
        centre = float(camp_mean[camp])
        row = {
            "outlet": code,
            "camp": camp,
            "n_articles": int(len(x)),
            "score": float(x.mean()),
            "camp_mean": centre,
            "value": float(x.mean() - centre),
            "ci90": None,
            "hatched": None,
            "shown": len(x) >= MIN_ARTICLES,
        }
        if len(x) >= 2:
            boots = rng.choice(x, size=(N_BOOT, len(x))).mean(axis=1) - centre
            lo, hi = np.percentile(boots, [5, 95])
            row["ci90"] = [float(lo), float(hi)]
            row["hatched"] = bool(lo <= 0 <= hi)
        rows.append(row)
    return pd.DataFrame(rows)


def v2_points(
    pairs: pd.DataFrame, mentions: pd.DataFrame, camps: pd.Series, column: str
) -> pd.DataFrame:
    m = mentions.assign(camp=mentions["entity"].map(camps))
    m = m[m["camp"].isin(("yes", "no"))]
    m["medium_code"] = m["id"].map(pairs.drop_duplicates("article_id")
                                   .set_index("article_id")["medium_code"])  # fmt: skip
    counts = m.groupby(["medium_code", "camp"]).size().unstack(fill_value=0)
    x = counts["yes"] / (counts["yes"] + counts["no"])
    cells = v1_cells(pairs, column).set_index(["outlet", "camp"])["value"]
    y = {
        o: cells.get((o, "yes"), np.nan) - cells.get((o, "no"), np.nan)
        for o in counts.index
    }
    out = pd.DataFrame({"x_yes_share": x, "y_tone_gap": pd.Series(y)})
    out["mentions_yes_no"] = counts["yes"] + counts["no"]
    out["publisher"] = out.index.map(PUBLISHER)
    return out.rename_axis("outlet").reset_index()


def colour_limit(cells: pd.DataFrame) -> float:
    """Symmetric scale limit: the largest |value| among shown cells, rounded up
    to 0.1. Computed once from the unmasked median map and reused everywhere."""
    v = cells.loc[cells["shown"], "value"].abs()
    return float(np.ceil(v.max() * 10) / 10) if len(v) else 1.0


def outlet_entities(
    pairs: pd.DataFrame, entities: pd.DataFrame, column: str
) -> pd.DataFrame:
    """Per outlet view: one row per (outlet, entity) with a defined score.

    score = mean over the outlet's articles of the pair score in `column`
    (one article counts once). Camp, label and kind come along for display.
    """
    d = pairs.dropna(subset=[column])
    out = (
        d.groupby(["medium_code", "entity"])
        .agg(score=(column, "mean"), n_articles=("article_id", "nunique"),
             camp=("camp", "first"))
        .reset_index()
    )  # fmt: skip
    ent = entities.set_index("entity")
    out["label"] = out["entity"].map(ent["label"]).fillna(out["entity"])
    out["kind"] = out["entity"].map(ent["kind"]).replace({"mixed": "person"})
    return out.rename(columns={"medium_code": "outlet"})
