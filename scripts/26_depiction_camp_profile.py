"""How each outlet depicts the yes and no camps of each 2021 vote, as counts.

    .venv/bin/python -u scripts/26_depiction_camp_profile.py

Implements docs/depiction_camp_figures_spec.md § 2-3 and § 7 checks 1-4.
Exploratory: the `overall` score failed the inter-model agreement bar
(alpha 0.54 de / 0.49 fr, bar 0.667), so nothing here is a validated measure.

Reads data/interim/depiction/pairs.parquet (scores and metadata, no text),
data/out/outlets.csv and the Swissvotes dataset. Keeps masked, replicate-0
organisation pairs of the yes, no and free-vote (`neutral`) camps, and
categorises each by the sign of `overall` (favourable / neutral / unfavourable,
n/a when missing). For every vote x outlet x camp, and pooled over the 13 votes
as outlet x camp, it writes counts, shares, net tone (p_fav - p_unf) and the
yes-minus-no gap, with 90 % article-level bootstrap intervals.

A gap describes how an outlet depicts the two camps' organisations. It is not
the outlet's position on the vote, and not evidence of intent or influence.

Writes data/out/depiction_camp_profile.parquet (one row per cell, dense grid,
counts and shares only, no article id) and data/out/depiction_camp_profile.json
(manifest). Deterministic: two runs at the same commit give byte-identical
files, so the manifest carries no timestamp.
"""

from __future__ import annotations

import json
import subprocess
from typing import Any

import numpy as np
import pandas as pd

from mediapos.config import DATA_INTERIM, DATA_OUT, DATA_RAW, REPO_ROOT
from mediapos.manifest import sha256_file

PAIRS = DATA_INTERIM / "depiction" / "pairs.parquet"
SWISSVOTES = DATA_RAW / "swissvotes" / "swissvotes_dataset.csv"
OUTLETS = DATA_OUT / "outlets.csv"
OUT_PARQUET = DATA_OUT / "depiction_camp_profile.parquet"
OUT_JSON = DATA_OUT / "depiction_camp_profile.json"

SEED = 0
RESAMPLES = 2000
LEVEL = 0.90  # percentile interval
THIN = 10  # scored pairs per camp, fixed 2026-12-04 before any figure (spec § 3)
CAMPS = ("yes", "no", "neutral")
CATS = ("fav", "neu", "unf", "na")
EXPECTED = {"yes": 1067, "no": 1235, "neutral": 98}  # spec § 2, read 2026-12-04
POOLED = "pooled"


def core_outlets() -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Code -> outlet name, outlet -> language, outlet order (de then fr, by rank)."""
    o = pd.read_csv(OUTLETS, dtype={"rank": int, "codes": str})
    o = o[o["role"] == "core"].sort_values("rank")
    code2outlet = {c: r.outlet for r in o.itertuples() for c in r.codes.split(">")}
    lang = dict(zip(o["outlet"], o["language"], strict=True))
    order = [r.outlet for r in o.itertuples() if r.language == "de"]
    order += [r.outlet for r in o.itertuples() if r.language == "fr"]
    return code2outlet, lang, order


def votes_2021(vote_ids: list[str]) -> list[dict[str, Any]]:
    sv = pd.read_csv(SWISSVOTES, sep=";", dtype=str, encoding="utf-8-sig")
    sv = sv[sv["anr"].isin(vote_ids)].copy()
    if sorted(sv["anr"]) != sorted(vote_ids):
        raise SystemExit(
            f"votes absent from Swissvotes: {set(vote_ids) - set(sv['anr'])}"
        )
    sv["date"] = pd.to_datetime(sv["datum"], format="%d.%m.%Y").dt.date.astype(str)
    sv = sv.sort_values(["date", "anr"])
    return [
        {"vote_id": r.anr, "date": r.date, "title_e": r.titel_kurz_e,
         "accepted": bool(int(r.annahme))}
        for r in sv.itertuples()
    ]  # fmt: skip


def select(pairs: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, int]]:
    """Spec § 2 filters, with the row count after each one."""
    steps: dict[str, int] = {"all_rows": len(pairs)}
    s = pairs[pairs["condition"] == "masked"]
    steps["condition=masked"] = len(s)
    s = s[s["replicate"] == 0]
    steps["replicate=0"] = len(s)
    s = s[s["kind"] == "organization"]
    steps["kind=organization"] = len(s)
    s = s[s["camp"].isin(CAMPS)]
    steps["camp in yes/no/neutral"] = len(s)
    return s.copy(), steps


def category(overall: pd.Series) -> pd.Series:
    cat = np.select(
        [overall > 0, overall == 0, overall < 0], ["fav", "neu", "unf"], "na"
    )
    return pd.Series(cat, index=overall.index)


def article_matrix(sel: pd.DataFrame) -> pd.DataFrame:
    """One row per article: pair counts per camp x category (12 columns)."""
    m = (
        sel.groupby(["article_id", "camp", "cat"])
        .size()
        .unstack(["camp", "cat"], fill_value=0)
    )
    cols = pd.MultiIndex.from_product([CAMPS, CATS], names=["camp", "cat"])
    return m.reindex(columns=cols, fill_value=0).sort_index()


def net_of(c: np.ndarray, k: int) -> np.ndarray:
    """Net tone of camp k from counts laid out as in `article_matrix` (last axis)."""
    fav, neu, unf = c[..., 4 * k], c[..., 4 * k + 1], c[..., 4 * k + 2]
    scored = fav + neu + unf
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(scored > 0, (fav - unf) / scored, np.nan)


def interval(x: np.ndarray) -> tuple[float, float, int]:
    """Percentile interval over defined resamples, and how many were undefined."""
    ok = x[np.isfinite(x)]
    if len(ok) == 0:
        return np.nan, np.nan, len(x)
    a = (1 - LEVEL) / 2
    lo, hi = np.percentile(ok, [100 * a, 100 * (1 - a)])
    return float(lo), float(hi), int(len(x) - len(ok))


def group_cells(m: pd.DataFrame, rng: np.random.Generator) -> dict[str, Any]:
    """Counts, nets, gap and their bootstrap intervals for one outlet [x vote]."""
    a = m.to_numpy(dtype=np.int64)
    n = len(a)
    tot = a.sum(axis=0)
    out: dict[str, Any] = {"undefined": {}}
    if n:
        w = rng.multinomial(n, np.full(n, 1.0 / n), size=RESAMPLES)  # articles drawn
        boot = w @ a
    for k, camp in enumerate(CAMPS):
        c = dict(zip(CATS, tot[4 * k : 4 * k + 4].tolist(), strict=True))
        scored = c["fav"] + c["neu"] + c["unf"]
        sub = a[:, 4 * k : 4 * k + 3].sum(axis=1)
        row = {
            "n_pairs": scored + c["na"], "n_na": c["na"], "n_scored": scored,
            "n_articles": int((sub > 0).sum()),
            "n_fav": c["fav"], "n_neu": c["neu"], "n_unf": c["unf"],
        }  # fmt: skip
        for cat in ("fav", "neu", "unf"):
            row[f"p_{cat}"] = c[cat] / scored if scored else np.nan
        row["net"] = float(net_of(tot, k)) if scored else np.nan
        row["net_lo"], row["net_hi"] = np.nan, np.nan
        if scored:
            row["net_lo"], row["net_hi"], und = interval(net_of(boot, k))
            out["undefined"][f"net_{camp}"] = und
        out[camp] = row
    gap = out["yes"]["net"] - out["no"]["net"]
    out["gap"], out["gap_lo"], out["gap_hi"] = gap, np.nan, np.nan
    if np.isfinite(gap):
        out["gap_lo"], out["gap_hi"], und = interval(net_of(boot, 0) - net_of(boot, 1))
        out["undefined"]["gap"] = und
    out["thin"] = bool(min(out["yes"]["n_scored"], out["no"]["n_scored"]) < THIN)
    return out


def main() -> int:
    code2outlet, lang, order = core_outlets()
    pairs = pd.read_parquet(PAIRS)
    sel, steps = select(pairs)

    # ---- check 1: counts after the filters (spec § 2) ----
    by_camp = {c: int((sel["camp"] == c).sum()) for c in CAMPS}
    print("rows after each filter:", json.dumps(steps))
    print("selected pairs per camp:", by_camp, "expected:", EXPECTED)
    if by_camp != EXPECTED:
        raise SystemExit("selected counts differ from spec § 2; stopping")
    unknown = set(sel["medium_code"]) - set(code2outlet)
    if unknown:
        raise SystemExit(f"medium codes not in outlets.csv: {sorted(unknown)}")
    if sel.duplicated(["article_id", "entity_id"]).any():
        raise SystemExit("an (article, entity) pair appears twice")
    if (sel.groupby("article_id")["vote_id"].nunique() > 1).any():
        raise SystemExit(
            "an article is scored for two votes; pooling would need a rule"
        )

    sel["outlet"] = sel["medium_code"].map(code2outlet)
    sel["cat"] = category(sel["overall"])
    na_split = {
        "models_said_na": int(sel["overall_is_na"].sum()),
        "no_valid_score": int((sel["overall"].isna() & ~sel["overall_is_na"]).sum()),
    }
    votes = votes_2021(sorted(sel["vote_id"].unique()))
    vote_ids = [v["vote_id"] for v in votes]

    rng = np.random.default_rng(SEED)
    rows: list[dict[str, Any]] = []
    undefined: dict[str, dict[str, int]] = {}
    empty = article_matrix(sel.iloc[:0])
    for vid in [*vote_ids, POOLED]:
        for outlet in order:
            g = sel[sel["outlet"] == outlet]
            if vid != POOLED:
                g = g[g["vote_id"] == vid]
            m = article_matrix(g) if len(g) else empty
            cell = group_cells(m, rng)
            if any(cell["undefined"].values()):
                undefined[f"{vid} | {outlet}"] = {
                    k: v for k, v in cell["undefined"].items() if v
                }
            for camp in CAMPS:
                rows.append(
                    {"vote_id": vid, "outlet": outlet, "language": lang[outlet],
                     "camp": camp, **cell[camp], "gap": cell["gap"],
                     "gap_lo": cell["gap_lo"], "gap_hi": cell["gap_hi"],
                     "thin": cell["thin"]}
                )  # fmt: skip
    prof = pd.DataFrame(rows)
    for c in ("n_pairs", "n_na", "n_scored", "n_articles", "n_fav", "n_neu", "n_unf"):
        prof[c] = prof[c].astype("int64")

    # ---- checks 2-4: each a claim about the table, shown with its numbers ----
    checks: dict[str, Any] = {
        "1_selected_counts": {"observed": by_camp, "expected": EXPECTED, "ok": True}
    }
    cats_sum = prof["n_fav"] + prof["n_neu"] + prof["n_unf"]
    checks["2_cell_identities"] = {
        "cells": int(len(prof)),
        "fav+neu+unf==n_scored": int((cats_sum == prof["n_scored"]).sum()),
        "n_scored+n_na==n_pairs": int(
            (prof["n_scored"] + prof["n_na"] == prof["n_pairs"]).sum()
        ),
    }
    checks["2_cell_identities"]["ok"] = checks["2_cell_identities"][
        "fav+neu+unf==n_scored"
    ] == len(prof) and checks["2_cell_identities"]["n_scored+n_na==n_pairs"] == len(
        prof
    )
    count_cols = ["n_pairs", "n_na", "n_scored", "n_fav", "n_neu", "n_unf"]
    per_vote = prof[prof["vote_id"] != POOLED]
    summed = per_vote.groupby(["outlet", "camp"])[count_cols].sum()
    pooled = prof[prof["vote_id"] == POOLED].set_index(["outlet", "camp"])[count_cols]
    pooled = pooled.loc[summed.index]
    checks["3_votes_sum_to_pooled"] = {
        "outlet_camp_cells": int(len(summed)),
        "cells_equal": int((summed == pooled).all(axis=1).sum()),
    }
    checks["3_votes_sum_to_pooled"]["ok"] = checks["3_votes_sum_to_pooled"][
        "cells_equal"
    ] == len(summed)
    checks["4_pairs_total"] = {
        "selected": int(len(sel)),
        "sum_n_pairs_vote_cells": int(per_vote["n_pairs"].sum()),
        "sum_n_pairs_pooled_cells": int(
            prof.loc[prof["vote_id"] == POOLED, "n_pairs"].sum()
        ),
    }
    checks["4_pairs_total"]["ok"] = checks["4_pairs_total"][
        "sum_n_pairs_vote_cells"
    ] == len(sel) and checks["4_pairs_total"]["sum_n_pairs_pooled_cells"] == len(sel)
    print(json.dumps(checks, indent=1))
    if not all(c["ok"] for c in checks.values()):
        raise SystemExit("a check failed")

    prof.to_parquet(OUT_PARQUET, index=False)
    vc = per_vote[per_vote["camp"].isin(["yes", "no"])]
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=REPO_ROOT
    ).stdout.strip()
    meta = {
        "script": "scripts/26_depiction_camp_profile.py",
        "spec": "docs/depiction_camp_figures_spec.md",
        "git_commit": commit,
        "exploratory": "overall below the agreement bar "
        "(alpha 0.54 de / 0.49 fr, bar 0.667)",
        "inputs": {
            "pairs": str(PAIRS.relative_to(REPO_ROOT)),
            "pairs_sha256": sha256_file(PAIRS),
            "swissvotes": str(SWISSVOTES.relative_to(REPO_ROOT)),
            "swissvotes_sha256": sha256_file(SWISSVOTES),
            "outlets_sha256": sha256_file(OUTLETS),
        },
        "filters": {
            "condition": "masked",
            "replicate": 0,
            "kind": "organization",
            "camp": list(CAMPS),
        },  # fmt: skip
        "rows_after_each_filter": steps,
        "selected_by_camp": by_camp,
        "na": na_split,
        "category": "sign of overall: >0 fav, =0 neu, <0 unf, "
        "missing n/a (left out of shares)",
        "window": "as in the depiction run: articles J-56 .. J+3",
        "bootstrap": {
            "unit": "article, all its pairs kept",
            "resamples": RESAMPLES,
            "seed": SEED,
            "interval": f"{LEVEL:.0%} percentile",
            "within": "outlet x vote; outlet across votes for pooled",
            "undefined_resamples": "a camp with no scored pair in a resample "
            "has no net; such resamples are left out of that interval",
            "cells_with_undefined_resamples": undefined,
        },  # fmt: skip
        "thin_threshold": THIN,
        "pooling": "pairs of all 13 votes added up; "
        "a vote with more coverage weighs more",
        "outlet_codes": {
            o: sorted(c for c, n in code2outlet.items() if n == o) for o in order
        },
        "outlet_order": order,
        "outlet_language": {o: lang[o] for o in order},
        "votes": votes,
        "summary": {
            "vote_outlet_camp_cells_with_pairs_yes_no_neutral": int(
                (per_vote["n_pairs"] > 0).sum()
            ),
            "vote_outlet_camp_cells_yes_no_with_pairs": int((vc["n_pairs"] > 0).sum()),
            "vote_outlet_camp_cells_yes_no_at_threshold": int(
                (vc["n_scored"] >= THIN).sum()
            ),
            "vote_outlet_not_thin": int(
                (~per_vote.drop_duplicates(["vote_id", "outlet"])["thin"]).sum()
            ),
            "pooled_outlet_not_thin": int(
                (
                    ~prof[prof["vote_id"] == POOLED].drop_duplicates("outlet")["thin"]
                ).sum()
            ),
        },
        "rows": int(len(prof)),
        "columns_note": "gap, gap_lo, gap_hi and thin belong to the outlet x vote and "
        "are repeated on its three camp rows",
        "output_sha256": sha256_file(OUT_PARQUET),
        "checks": checks,
        "checks_elsewhere": {
            "5_hand_recompute": "notebooks/05_depiction_by_camp.ipynb",
            "6_byte_identical_rerun": "two runs compared by sha256, outside the script",
        },
    }
    OUT_JSON.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({k: meta[k] for k in ("rows", "na", "summary")}, indent=1))
    print("cells with undefined bootstrap resamples:", len(undefined))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
