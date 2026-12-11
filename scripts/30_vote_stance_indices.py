"""B and B* per outlet × vote, period means, and the § 6 checks of the 2021 run.

    .venv/bin/python -u scripts/30_vote_stance_indices.py PHASE

Spec: docs/vote_stance_spec.md (§ 4.3, § 5, § 6).

Phases:
- indices: kept labels per (article, vote) from the raw calls (§ 4.2), then
  the § 4.3 counts, B, left–right and thematic B*, 90 % bootstrap intervals
  (2,000 draws, seed 0) and the period means. Writes, in data/out/:
  article_stance_labels.parquet, vote_stance_indices.parquet / .csv,
  vote_stance_period.csv.
- checks: every § 6 number next to its bar, plus the manifest, written to
  data/out/vote_stance.json.

Nothing written here holds article text, an evidence quote or a model reason.
B describes the push of the coverage, never an outlet's recommendation.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys

import krippendorff
import numpy as np
import pandas as pd

from mediapos import vote_stance as vs
from mediapos.config import DATA_OUT, REPO_ROOT


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look their module up there
    spec.loader.exec_module(mod)
    return mod


rt = _load("29_article_stance")

LABELS_OUT = DATA_OUT / "article_stance_labels.parquet"
INDICES_OUT = DATA_OUT / "vote_stance_indices.parquet"
INDICES_CSV = DATA_OUT / "vote_stance_indices.csv"
PERIOD_OUT = DATA_OUT / "vote_stance_period.csv"
AXES_CSV = DATA_OUT / "vote_axes.csv"
JSON_OUT = DATA_OUT / "vote_stance.json"
POOLED = rt.WORK / "pooled_b.json"

SEED = 0

# Bars set in the spec before the run (§ 6). Never changed after a result.
ALPHA_USE, ALPHA_RELIABLE = 0.667, 0.80
CONSENSUS_FLAG = 0.15
LR_AGREEMENT_MIN = 0.80
STABILITY_MIN = 0.90
INVALID_MAX = 0.10
QUOTE_FAIL_MAX = 0.10
N_BOOT_ALPHA = 1_000


# ----------------------------------------------------------------- inputs ----


def axes_table() -> pd.DataFrame:
    # keep_default_na=False: "n/a" is a value, not a missing cell.
    t = pd.read_csv(
        AXES_CSV, dtype={"vote_id": str}, keep_default_na=False, na_values=[""]
    )
    for a in vs.AXES:
        t[a] = t[a].astype(object).where(t[a].notna(), None)
        t[a] = t[a].map(lambda x: None if x is None else str(x).replace(".0", ""))
    return t


def labels_table(state: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Kept label per (article, vote), every pair present; and the parsed calls."""
    articles, _, _ = rt.load_inputs()
    active = rt.active_slots(state)
    calls = rt.parse_stance(state, articles, rt.all_slots(state))
    pairs = rt.pair_table(calls, active, replicate=0)
    meta = articles[
        [
            "article_id",
            "vote_id",
            "medium_code",
            "outlet",
            "language",
            "local_date",
            "lag_days",
        ]
    ]
    out = meta.merge(
        pairs, on=["article_id", "vote_id"], how="left", validate="one_to_one"
    )
    out["n_valid"] = out["n_valid"].fillna(0).astype(int)
    out["status"] = out["status"].fillna("incomplete")
    for s in active:
        out[f"label_{s}"] = (
            out[f"label_{s}"].astype(object).where(out[f"label_{s}"].notna(), None)
        )
    r0 = calls[(calls["replicate"] == 0) & calls["model"].isin(active)]
    # Only the pairs that exist (a two-level pivot with dropna=False would cross
    # every article with every vote).
    q = r0.set_index(["article_id", "vote_id", "model"])["quote_ok"].unstack("model")
    q = q.reindex(columns=active)
    q.columns = [f"quote_ok_{s}" for s in q.columns]
    out = out.merge(q.reset_index(), on=["article_id", "vote_id"], how="left")
    for c in q.columns:
        out[c] = out[c].astype("boolean")
    out["label"] = out["label"].astype(object).where(out["label"].notna(), None)
    out["value"] = out["label"].map(vs.label_value).astype("Int64")
    out["local_date"] = out["local_date"].astype(str)
    cols = [
        "article_id",
        "vote_id",
        "medium_code",
        "outlet",
        "language",
        "local_date",
        "lag_days",
        *[f"label_{s}" for s in active],
        "n_valid",
        "label",
        "value",
        "status",
        *[f"quote_ok_{s}" for s in active],
    ]
    return out[cols].sort_values(["vote_id", "outlet", "article_id"]).reset_index(
        drop=True
    ), calls


# ---------------------------------------------------------------- indices ----


def cell_row(labels: list, axes: dict) -> dict:
    c = vs.counts(labels)
    b = vs.b_index(c["n_pro"], c["n_con"], c["n_mixed"], c["n_neutral"])
    lo, hi = vs.bootstrap_b(labels, seed=SEED) if labels else (None, None)
    row = {
        **c,
        "n_articles": len(labels),
        "b": b,
        "b_lo": lo,
        "b_hi": hi,
        "thin": c["n_counted"] < vs.THIN,
    }
    for a in vs.AXES:
        name = "lr" if a == "left_right" else a
        val = vs.axis_number(axes[a])
        row[f"bstar_{name}"] = vs.b_star(b, val)
        row[f"bstar_{name}_lo"], row[f"bstar_{name}_hi"] = vs.scale_interval(
            lo, hi, val
        )
    return row


def phase_indices(state: dict) -> None:
    labels, _ = labels_table(state)
    LABELS_OUT.parent.mkdir(parents=True, exist_ok=True)
    labels.to_parquet(LABELS_OUT, index=False)
    axes = axes_table().set_index("vote_id")
    _, votes, _ = rt.load_inputs()
    vdate = votes.set_index("vote_id")["date"].astype(str).to_dict()
    outlets = (
        labels[["outlet", "language"]]
        .drop_duplicates()
        .sort_values(["language", "outlet"])
    )
    rows = []
    for o in outlets.itertuples():
        for vid in sorted(vdate, key=lambda v: (vdate[v], v)):
            cell = labels[(labels["outlet"] == o.outlet) & (labels["vote_id"] == vid)]
            ax = {a: axes.at[vid, a] for a in vs.AXES}
            rows.append(
                {
                    "outlet": o.outlet,
                    "language": o.language,
                    "vote_id": vid,
                    "date": vdate[vid],
                    **cell_row(cell["label"].tolist(), ax),
                }
            )
    idx = pd.DataFrame(rows)
    for c in [c for c in idx.columns if c.startswith(("b", "bstar"))]:
        idx[c] = idx[c].astype(float)
    idx.to_parquet(INDICES_OUT, index=False)
    idx.to_csv(INDICES_CSV, index=False, float_format="%.6f")

    period = []
    for (outlet, lang), g in idx.groupby(["outlet", "language"], sort=False):
        row = {"outlet": outlet, "language": lang}
        for a in ["lr", *vs.THEMATIC]:
            vals = [None if pd.isna(x) else float(x) for x in g[f"bstar_{a}"]]
            mean, n = vs.period_mean(vals, g["thin"].tolist())
            row[f"mean_bstar_{a}"], row[f"n_votes_{a}"] = mean, n
        row["n_cells_not_thin"] = int((~g["thin"]).sum())
        row["n_articles"] = int(g["n_articles"].sum())
        period.append(row)
    pd.DataFrame(period).to_csv(PERIOD_OUT, index=False, float_format="%.6f")

    pooled = {}
    for (vid, lang), g in labels.groupby(["vote_id", "language"]):
        c = vs.counts(g["label"].tolist())
        pooled[f"{vid}|{lang}"] = {
            **c,
            "b": vs.b_index(c["n_pro"], c["n_con"], c["n_mixed"], c["n_neutral"]),
        }
    POOLED.write_text(json.dumps(pooled, indent=1))
    state["indices"] = {
        "at": rt.now(),
        "cells": len(idx),
        "cells_with_b": int(idx["b"].notna().sum()),
        "cells_not_thin": int((~idx["thin"]).sum()),
        "status": labels["status"].value_counts().to_dict(),
    }
    print(json.dumps(state["indices"]), flush=True)


# ----------------------------------------------------------------- checks ----


def alpha(matrix: np.ndarray, level: str) -> float:
    m = np.asarray(matrix, dtype=float)
    if (np.sum(~np.isnan(m), axis=0) >= 2).sum() < 2:
        return float("nan")
    try:
        return float(krippendorff.alpha(reliability_data=m, level_of_measurement=level))
    except (ValueError, ZeroDivisionError):
        return float("nan")


def boot_alpha(m: np.ndarray, level: str, n: int = N_BOOT_ALPHA) -> list[float]:
    """95 % percentile interval, units resampled, seed 0 (reported, not a bar)."""
    rng = np.random.default_rng(SEED)
    keep = np.sum(~np.isnan(m), axis=0) >= 2
    m = m[:, keep]
    if m.shape[1] < 10:
        return [float("nan"), float("nan")]
    stats = [
        alpha(m[:, rng.integers(0, m.shape[1], m.shape[1])], level) for _ in range(n)
    ]
    return [float(np.nanpercentile(stats, 2.5)), float(np.nanpercentile(stats, 97.5))]


def matrix(labels: pd.DataFrame, slots: list[str], encode: dict) -> np.ndarray:
    """Models × units, the encoded label, NaN for no valid call or an unmapped label."""
    return np.array(
        [
            [
                np.nan if x is None or encode.get(x) is None else encode[x]
                for x in labels[f"label_{s}"]
            ]
            for s in slots
        ],
        dtype=float,
    )


ENC4 = {
    lab: {"pro": 0, "con": 1, "zero": 2, "no_argument": 3}[vs.CLASS4[lab]]
    for lab in vs.LABELS
}
ENC5 = {lab: k for k, lab in enumerate(vs.LABELS)}
ENC_ORD = {lab: vs.VALUE[lab] for lab in vs.LABELS if vs.VALUE[lab] is not None}


def agreement(labels: pd.DataFrame, slots: list[str]) -> dict:
    out = {}
    for lang in ("de", "fr", "all"):
        f = labels if lang == "all" else labels[labels["language"] == lang]
        m4 = matrix(f, slots, ENC4)
        a4 = alpha(m4, "nominal")
        out[lang] = {
            "units": len(f),
            "alpha_4class_nominal": a4,
            "alpha_4class_ci95": boot_alpha(m4, "nominal"),
            "alpha_5label_nominal": alpha(matrix(f, slots, ENC5), "nominal"),
            "alpha_value_ordinal": alpha(matrix(f, slots, ENC_ORD), "ordinal"),
        }
        if lang != "all":
            out[lang]["gate_passes"] = bool(a4 >= ALPHA_USE)
            out[lang]["reliable"] = bool(a4 >= ALPHA_RELIABLE)
            out[lang]["verdict"] = "result" if a4 >= ALPHA_USE else "exploratory"
    return out


def confusions(labels: pd.DataFrame, slots: list[str]) -> dict:
    out = {}
    for a, b in itertools.combinations(slots, 2):
        f = labels[labels[f"label_{a}"].notna() & labels[f"label_{b}"].notna()]
        ct = pd.crosstab(f[f"label_{a}"], f[f"label_{b}"]).reindex(
            index=list(vs.LABELS), columns=list(vs.LABELS), fill_value=0
        )
        out[f"{a}~{b}"] = {
            "rows": a,
            "cols": b,
            "n": int(len(f)),
            "share_identical": float(np.trace(ct.to_numpy()) / max(len(f), 1)),
            "matrix": {r: {c: int(ct.at[r, c]) for c in ct.columns} for r in ct.index},
        }
    return out


def consensus(labels: pd.DataFrame) -> dict:
    nolabel = labels["status"].isin(["split", "incomplete"])
    by_lang = {}
    for lang, g in labels.groupby("language"):
        share = float(nolabel[g.index].mean())
        by_lang[lang] = {
            "share_split_incomplete": share,
            "n": len(g),
            "split": int((g["status"] == "split").sum()),
            "incomplete": int((g["status"] == "incomplete").sum()),
            "flagged": share > CONSENSUS_FLAG,
        }
    by_outlet = {o: float(nolabel[g.index].mean()) for o, g in labels.groupby("outlet")}
    return {
        "bar": f"> {CONSENSUS_FLAG} in a language is flagged",
        "by_language": by_lang,
        "by_outlet": by_outlet,
        "status": labels["status"].value_counts().to_dict(),
    }


def axis_checks(checks: pd.DataFrame) -> tuple[dict, dict]:
    axes = axes_table()
    agree = {}
    for a in vs.AXES:
        st = axes[f"{a}_status"].value_counts().to_dict()
        agree[a] = {k: int(st.get(k, 0)) for k in ("unanimous", "majority", "split")}
        agree[a]["kept_na"] = int((axes[a] == vs.NA).sum())
    agree["left_right_split_votes"] = axes.loc[
        axes["left_right_status"] == "split", "vote_id"
    ].tolist()
    c = checks.set_index("vote_id")
    rows = []
    for r in axes.itertuples():
        rule = vs.party_rule(
            c.at[r.vote_id, "rec_sps"],
            c.at[r.vote_id, "rec_gps"],
            c.at[r.vote_id, "rec_svp"],
        )
        kept = vs.axis_number(r.left_right)
        rows.append(
            {
                "vote_id": r.vote_id,
                "rule": rule,
                "kept": kept,
                "status": r.left_right_status,
                "agrees": rule != 0 and kept == rule,
            }
        )
    nz = [x for x in rows if x["rule"] != 0]
    share = sum(x["agrees"] for x in nz) / len(nz) if nz else float("nan")
    lr = {
        "bar": LR_AGREEMENT_MIN,
        "n": len(nz),
        "agree": sum(x["agrees"] for x in nz),
        "share": share,
        "passes": bool(share >= LR_AGREEMENT_MIN),
        "rule_zero_votes": [x["vote_id"] for x in rows if x["rule"] == 0],
        "disagreements": [x for x in nz if not x["agrees"]],
        "by_vote": rows,
        "note": "a split left_right counts as a disagreement; rule: check only",
    }
    return agree, lr


def fog_check(checks: pd.DataFrame) -> dict:
    pooled = json.loads(POOLED.read_text())
    out = {}
    for lang, col in (("de", "mediaton_d"), ("fr", "mediaton_f")):
        x, y, ids = [], [], []
        for r in checks.sort_values("vote_id").itertuples():
            b = pooled.get(f"{r.vote_id}|{lang}", {}).get("b")
            if b is not None and pd.notna(getattr(r, col)):
                x.append(b)
                y.append(float(getattr(r, col)))
                ids.append(r.vote_id)
        rho, p = (
            vs.spearman_exact(x, y) if len(x) >= 3 else (float("nan"), float("nan"))
        )
        out[lang] = {
            "n": len(x),
            "rho": rho,
            "p_exact_two_sided": p,
            "votes": ids,
            "pooled_b": dict(zip(ids, x, strict=True)),
            "fog": dict(zip(ids, y, strict=True)),
        }
    out["bar"] = "reported, not a gate: fög's outlets and coding differ from ours"
    return out


def stability(calls: pd.DataFrame, slots: list[str], state: dict) -> dict:
    pairs = set(state.get("replicates", {}).get("pairs", []))
    out = {"bar": STABILITY_MIN, "n_pairs": len(pairs)}
    for s in slots:
        c = calls[(calls["model"] == s) & calls["error"].isna()].copy()
        c["pair"] = c["article_id"] + "|" + c["vote_id"]
        c = c[c["pair"].isin(pairs)]
        w = c.pivot_table(
            index="pair", columns="replicate", values="label", aggfunc="first"
        )
        both = w.dropna() if {0, 1} <= set(w.columns) else w.iloc[0:0]
        share = float((both[0] == both[1]).mean()) if len(both) else float("nan")
        out[s] = {
            "n_compared": int(len(both)),
            "share_identical": share,
            "flagged": bool(share < STABILITY_MIN),
        }
    return out


def health_check(calls: pd.DataFrame, slots: list[str], state: dict) -> dict:
    r0 = calls[calls["replicate"] == 0]
    h = rt.health(r0[r0["model"].isin(slots)], dict.fromkeys(slots, 3_024))
    probe = state.get("probe", {}).get("models", {})
    for s in slots:
        h[s]["structured_output_p0"] = probe.get(s, {}).get(
            "structured_output_supported"
        )
        h[s]["invalid_over_bar"] = bool((h[s]["invalid_rate"] or 0) > INVALID_MAX)
        h[s]["quote_fail_flagged"] = bool(
            (h[s]["quote_fail_rate"] or 0) > QUOTE_FAIL_MAX
        )
    return {"bars": {"invalid_max": INVALID_MAX, "quote_fail_max": QUOTE_FAIL_MAX}, **h}


def vote_table(checks: pd.DataFrame) -> list[dict]:
    """The 13 votes: titles, type, national result (Supabase `vote_results`), rule."""
    from mediapos.remote_inputs import client

    _, votes, _ = rt.load_inputs()
    res = (
        client()
        .table("vote_results")
        .select("vote_id,accepted,yes_share")
        .eq("level", "national")
        .in_("vote_id", votes["vote_id"].tolist())
        .execute()
        .data
    )
    res = {r["vote_id"]: r for r in res}
    axes = axes_table().set_index("vote_id")
    c = checks.set_index("vote_id")
    out = []
    for v in votes.sort_values(["date", "vote_id"]).to_dict("records"):
        vid = v["vote_id"]
        out.append(
            {
                "vote_id": vid,
                "date": str(v["date"]),
                "type": v["type"],
                "title_en": v["title_en"],
                "title_de": v["title_de"],
                "title_fr": v["title_fr"],
                "accepted": res.get(vid, {}).get("accepted"),
                "yes_share": res.get(vid, {}).get("yes_share"),
                "party_rule": vs.party_rule(
                    c.at[vid, "rec_sps"], c.at[vid, "rec_gps"], c.at[vid, "rec_svp"]
                ),
                "axes": {a: axes.at[vid, a] for a in vs.AXES},
                "axes_status": {a: axes.at[vid, f"{a}_status"] for a in vs.AXES},
            }
        )
    return out


def phase_checks(state: dict) -> None:
    labels = pd.read_parquet(LABELS_OUT)
    for c in [c for c in labels.columns if c.startswith("label")]:
        labels[c] = labels[c].astype(object).where(labels[c].notna(), None)
    _, _, checks = rt.load_inputs()
    articles, _, _ = rt.load_inputs()
    slots = rt.active_slots(state)
    calls = rt.parse_stance(state, articles, rt.all_slots(state))
    ag = agreement(labels, slots)
    axis_agree, lr = axis_checks(checks)
    report = {
        "spec": "docs/vote_stance_spec.md",
        "codebook": "docs/vote_stance_codebook.md",
        "created_at": rt.now(),
        "git_commit": rt.git_commit(),
        "models": {s: rt.slot_config(state, s) for s in rt.all_slots(state)},
        "active": slots,
        "standin": state.get("standin", {}),
        "standin_reason": state.get("standin_reason", {}),
        "max_tokens": {
            "axes": state.get("max_tokens_axes", vs.MAX_TOKENS_AXES),
            "stance": state.get("max_tokens_stance", vs.MAX_TOKENS_STANCE),
        },
        "deviations": state.get("deviations", []),
        "shas": {
            "axes_codebook": vs.AXES_CODEBOOK_SHA,
            "axes_prompt": vs.AXES_PROMPT_SHA,
            "stance_codebook": vs.STANCE_CODEBOOK_SHA,
            "stance_prompt": vs.STANCE_PROMPT_SHA,
        },
        "inputs": state.get("inputs"),
        "thin_threshold": vs.THIN,
        "thin_threshold_status": "provisional (spec § 11), not confirmed before P9",
        "seed": SEED,
        "counts": {
            "pairs": len(labels),
            "by_language": labels.groupby("language").size().to_dict(),
            "calls_replicate_0": int((calls["replicate"] == 0).sum()),
            "calls_replicate_1": int((calls["replicate"] == 1).sum()),
            "kept_labels": labels["label"].value_counts().to_dict(),
        },
        "phases": {
            k: state.get(k)
            for k in (
                "probe",
                "axes",
                "fixtures",
                "pilot",
                "store_axes",
                "store_stance",
                "indices",
            )
        },
        "checks": {
            "article_agreement": ag,
            "confusion_by_model_pair": confusions(labels, slots),
            "consensus_coverage": consensus(labels),
            "vote_axis_agreement": axis_agree,
            "left_right_external": lr,
            "fog": fog_check(checks),
            "stability": stability(calls, slots, state),
            "health": health_check(calls, slots, state),
        },
        "gate": {lang: ag[lang]["verdict"] for lang in ("de", "fr")},
        "votes": vote_table(checks),
    }
    JSON_OUT.write_text(
        json.dumps(rt.er.nan_to_none(report), indent=1, ensure_ascii=False, default=str)
        + "\n"
    )
    summary = {
        "alpha4": {k: ag[k]["alpha_4class_nominal"] for k in ("de", "fr")},
        "gate": report["gate"],
        "lr": {k: lr[k] for k in ("n", "agree", "share")},
        "fog": {k: report["checks"]["fog"][k]["rho"] for k in ("de", "fr")},
        "stability": {
            s: report["checks"]["stability"][s]["share_identical"] for s in slots
        },
    }
    print(json.dumps(summary, indent=1), flush=True)


PHASES = {"indices": phase_indices, "checks": phase_checks}


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 1 or args[0] not in PHASES:
        print(f"usage: 30_vote_stance_indices.py {{{'|'.join(PHASES)}}}")
        return 2
    return rt.run_phase(PHASES, args[0], "30")


if __name__ == "__main__":
    raise SystemExit(main())
