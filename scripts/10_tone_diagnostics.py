"""The diagnostics of the LLM tone run, read before any outlet comparison.

    .venv/bin/python scripts/10_tone_diagnostics.py

Reads the local parquet files written by 09_fetch_tone_results.py and
data/review/a631_camps.csv, prints every number of docs/tone_llm_spec.md § 5
with its pre-set bar, and writes data/interim/a631_tone_llm_diagnostics.json.
Every bootstrap uses mediapos.config.SEED.

Only rows of the current codebook and prompt hash are used: replicate 0 for
everything, replicate 1 for run-to-run stability.

The name-effect regression reads the spec's `delta ~ masked + entity + outlet`
as: one row per (pair, condition) whose median is defined, y = that median,
`masked` a 0/1 dummy, entity and outlet fixed effects, standard errors
clustered by pair, on the pairs that have a median in both conditions. Its
slope is the mean shift a mask causes.
"""

from __future__ import annotations

import json
from collections import Counter

import krippendorff
import numpy as np
import pandas as pd

from mediapos.config import DATA_INTERIM, SEED
from mediapos.tone_llm import CUES, PROMPT_SHA, codebook_text, pair_table, sha256

CALLS_FILE = DATA_INTERIM / "a631_tone_llm_calls.parquet"
PAIRS_FILE = DATA_INTERIM / "a631_tone_llm_pairs.parquet"
OUT = DATA_INTERIM / "a631_tone_llm_diagnostics.json"
CAMPS_FILE = "data/review/a631_camps.csv"
N_BOOT = 2000

# Bars fixed in the spec before the run. Never changed after seeing a result.
ALPHA_USE, ALPHA_RELIABLE = 0.667, 0.80
SLOPE_MAX = 0.10
INVALID_MAX = 0.10


def verdict(ok: bool) -> str:
    return "PASS" if ok else "FAIL"


def value(row: pd.Series) -> object:
    if isinstance(row["error"], str):
        return None
    if row["is_na"] is True:
        return "n/a"
    return int(row["label"])


def alpha(matrix: np.ndarray) -> float:
    return float(
        krippendorff.alpha(
            reliability_data=matrix,
            level_of_measurement="ordinal",
            value_domain=[-2, -1, 0, 1, 2],
        )
    )


def label_matrix(calls: pd.DataFrame, slots: list[str], condition: str) -> pd.DataFrame:
    """Models x pairs, valid non-n/a labels, NaN elsewhere."""
    c = calls[(calls["condition"] == condition)].copy()
    c["v"] = [v if isinstance(v, int) else np.nan for v in c["value"]]
    m = c.pivot_table(index="model", columns=["article_id", "entity"], values="v",
                      aggfunc="first", dropna=False)  # fmt: skip
    return m.reindex(slots)


def boot_alpha(m: pd.DataFrame, rng: np.random.Generator) -> tuple[float, float]:
    arr = m.to_numpy(dtype=float)
    n = arr.shape[1]
    stats = []
    for _ in range(N_BOOT // 4):  # alpha is slow; 500 resamples
        idx = rng.integers(0, n, n)
        stats.append(alpha(arr[:, idx]))
    return float(np.nanpercentile(stats, 2.5)), float(np.nanpercentile(stats, 97.5))


def boot_mean(x: np.ndarray, rng: np.random.Generator) -> tuple[float, float]:
    if len(x) < 2:
        return (float("nan"), float("nan"))
    means = rng.choice(x, size=(N_BOOT, len(x)), replace=True).mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def fe_regression(pairs: pd.DataFrame) -> dict:
    """median ~ masked + entity FE + outlet FE, SE clustered by pair.

    Only pairs with a median in both conditions enter: a pair that loses its
    median when masked (e.g. it turns n/a) would otherwise move the slope
    through who is in each condition rather than through the mask.
    """
    rows = []
    for r in pairs.dropna(subset=["u_median", "m_median"]).itertuples():
        for masked, y in ((0, r.u_median), (1, r.m_median)):
            if y is not None and not pd.isna(y):
                rows.append((f"{r.article_id}|{r.entity}", r.entity, r.medium_code,
                             masked, float(y)))  # fmt: skip
    d = pd.DataFrame(rows, columns=["pair", "entity", "outlet", "masked", "y"])
    x = pd.concat(
        [
            pd.Series(1.0, index=d.index, name="const"),
            d["masked"].astype(float),
            pd.get_dummies(d["entity"], prefix="e", drop_first=True, dtype=float),
            pd.get_dummies(d["outlet"], prefix="o", drop_first=True, dtype=float),
        ],
        axis=1,
    ).to_numpy()
    y = d["y"].to_numpy()
    xtx_inv = np.linalg.pinv(x.T @ x)
    beta = xtx_inv @ x.T @ y
    resid = y - x @ beta
    # Cluster-robust (CR1) by pair.
    groups = d["pair"].to_numpy()
    meat = np.zeros((x.shape[1], x.shape[1]))
    for g in np.unique(groups):
        idx = groups == g
        s = x[idx].T @ resid[idx]
        meat += np.outer(s, s)
    n, k, g_n = len(y), np.linalg.matrix_rank(x), len(np.unique(groups))
    scale = g_n / (g_n - 1) * (n - 1) / (n - k)
    cov = scale * xtx_inv @ meat @ xtx_inv
    b, se = float(beta[1]), float(np.sqrt(cov[1, 1]))
    lo, hi = b - 1.96 * se, b + 1.96 * se
    return {
        "beta_masked": b,
        "se": se,
        "ci95": [lo, hi],
        "n_obs": int(n),
        "n_pairs_clusters": int(g_n),
        "n_pairs_both_conditions": int(d.groupby("pair").size().eq(2).sum()),
        "pass": bool(abs(b) < SLOPE_MAX and lo <= 0 <= hi),
    }


def name_effect_size(pairs: pd.DataFrame) -> dict:
    both = pairs.dropna(subset=["u_median", "m_median"])
    delta = both["delta_median"].astype(float)
    return {
        "pairs_with_both_medians": int(len(both)),
        "share_median_changes": float((delta != 0).mean()) if len(both) else None,
        "delta_mean": float(delta.mean()),
        "delta_median": float(delta.median()),
        "delta_sd": float(delta.std()),
        "delta_distribution": {
            f"{k:g}": int(v) for k, v in delta.value_counts().sort_index().items()
        },
    }


def main() -> None:
    rng = np.random.default_rng(SEED)
    codebook_sha = sha256(codebook_text())
    calls = pd.read_parquet(CALLS_FILE)
    calls = calls[(calls["codebook_sha"] == codebook_sha)
                  & (calls["prompt_sha"] == PROMPT_SHA)].copy()  # fmt: skip
    calls["value"] = calls.apply(value, axis=1)
    camps = pd.read_csv(CAMPS_FILE).set_index("entity")["camp"]
    out: dict = {"codebook_sha": codebook_sha, "prompt_sha": PROMPT_SHA, "seed": SEED}

    main_calls = calls[calls["replicate"] == 0]
    slots_all = sorted(main_calls["model"].unique())
    print(f"codebook {codebook_sha[:12]}, prompt {PROMPT_SHA[:12]}, seed {SEED}")
    counts = main_calls.groupby(["model", "condition"]).size().unstack()
    print(f"\nReplicate 0 rows ({len(main_calls):,}):\n{counts.to_string()}")
    out["rows"] = {"replicate0": int(len(main_calls)),
                   "replicate1": int((calls["replicate"] == 1).sum()),
                   "by_model_condition": {f"{m}/{c}": int(n) for (m, c), n in
                                          main_calls.groupby(["model", "condition"]).size().items()}}  # fmt: skip

    # ---- instrument health -------------------------------------------------
    print("\n== Instrument health (bar: a model with > 10 % invalid calls is excluded)")
    health = {}
    for model, g in main_calls.groupby("model"):
        invalid = g["error"].notna()
        valid = g[~invalid]
        labelled = g[(g["error"].isna() & ~g["is_na"].eq(True))
                     | g["error"].eq("no valid quote")]  # fmt: skip
        cues = Counter(c for s in valid["cues"] for c in json.loads(s) or [])
        h = {
            "calls": int(len(g)),
            "invalid_rate": float(invalid.mean()),
            "invalid_reasons": g.loc[invalid, "error"].str[:30].value_counts().to_dict(),
            "na_rate_of_valid": float(valid["is_na"].eq(True).mean()),
            "valid_quote_rate_among_labels": float(
                (labelled["n_quotes_valid"].fillna(0) > 0).mean()
            ),
            "label_distribution": {str(k): int(v) for k, v in
                                   valid["value"].astype(str).value_counts().items()},
            "cues": {c: int(cues.get(c, 0)) for c in CUES},
            "reasoning_tokens": int(g["reasoning_tokens"].fillna(0).sum()),
            "excluded": bool(invalid.mean() > INVALID_MAX),
        }  # fmt: skip
        health[model] = h
        print(f"  {model:8} {verdict(not h['excluded'])}  invalid {h['invalid_rate']:.2%} "
              f"{h['invalid_reasons']}  n/a {h['na_rate_of_valid']:.1%} of valid  "
              f"quoted {h['valid_quote_rate_among_labels']:.1%}  "
              f"reasoning tokens {h['reasoning_tokens']}")  # fmt: skip
        print(f"           labels {h['label_distribution']}")
        print(f"           cues {dict(cues.most_common())}")
    out["health"] = health
    slots = [s for s in slots_all if not health[s]["excluded"]]
    out["models_used"] = slots
    print(f"  models used: {slots}")

    # Pairs from the models kept (same rules as tone_pairs).
    frame = main_calls.astype({"label": object, "leak_count": object})
    frame["label"] = frame["label"].map(lambda v: None if pd.isna(v) else int(v))
    pairs = pair_table(frame, slots)
    meta = main_calls.groupby("article_id")["medium_code"].first()
    pairs["medium_code"] = pairs["article_id"].map(meta)
    pairs["camp"] = pairs["entity"].map(camps).fillna("none")

    # ---- agreement ---------------------------------------------------------
    print(f"\n== Agreement between models: Krippendorff's alpha, ordinal "
          f"(bar: >= {ALPHA_USE} to use, >= {ALPHA_RELIABLE} reliable)")  # fmt: skip
    agreement = {}
    for cond in ("unmasked", "masked"):
        m = label_matrix(main_calls, slots, cond)
        a = alpha(m.to_numpy(dtype=float))
        lo, hi = boot_alpha(m, rng)
        n_units = int((m.notna().sum() >= 2).sum())
        agreement[cond] = {
            "alpha": a,
            "ci95_bootstrap": [lo, hi],
            "pairable_units": n_units,
        }
        print(f"  {cond:8} alpha = {a:.3f}  (95 % bootstrap CI {lo:.3f}–{hi:.3f}; "
              f"{n_units:,} pairs with >= 2 labels)")  # fmt: skip
    # Pairwise, unmasked: which model is the odd one out.
    m = label_matrix(main_calls, slots, "unmasked")
    pairwise = {}
    for i, a_ in enumerate(slots):
        for b_ in slots[i + 1 :]:
            pairwise[f"{a_}-{b_}"] = alpha(m.loc[[a_, b_]].to_numpy(dtype=float))
    agreement["pairwise_unmasked"] = pairwise
    print(f"  pairwise (unmasked): { {k: round(v, 3) for k, v in pairwise.items()} }")
    a_u = agreement["unmasked"]["alpha"]
    agreement["use_bar_pass"] = bool(a_u >= ALPHA_USE)
    agreement["reliable_bar_pass"] = bool(a_u >= ALPHA_RELIABLE)
    print(f"  unmasked alpha >= {ALPHA_USE}: {verdict(a_u >= ALPHA_USE)}; "
          f">= {ALPHA_RELIABLE}: {verdict(a_u >= ALPHA_RELIABLE)}")  # fmt: skip
    out["agreement"] = agreement

    # ---- run-to-run stability ----------------------------------------------
    print("\n== Run-to-run stability, replicate 0 vs 1 "
          "(bar: a model whose test-retest alpha is below the inter-model alpha is flagged)")  # fmt: skip
    stab = {}
    rep = calls[calls["replicate"] == 1]
    if rep.empty:
        print("  no replicate rows")
    for model, g1 in rep.groupby("model"):
        k = ["article_id", "entity", "condition"]
        g0 = main_calls[main_calls["model"] == model].set_index(k)["value"]
        g1 = g1.set_index(k)["value"]
        both = pd.concat([g0.rename("r0"), g1.rename("r1")], axis=1, join="inner")
        valid = both.dropna()
        exact = float((valid["r0"].astype(str) == valid["r1"].astype(str)).mean())
        num = both.map(lambda v: v if isinstance(v, int) else np.nan)
        a = alpha(num.T.to_numpy(dtype=float))
        flagged = bool(a < a_u)
        stab[model] = {"units": int(len(both)), "both_valid": int(len(valid)),
                       "exact_agreement": exact, "alpha_test_retest": a, "flagged": flagged}  # fmt: skip
        print(f"  {model:8} exact agreement {exact:.1%} on {len(valid)} units, "
              f"test-retest alpha {a:.3f} -> {'FLAGGED' if flagged else 'not flagged'}")  # fmt: skip
    out["stability"] = stab

    # ---- name effect -------------------------------------------------------
    print("\n== Name effect: size (reported)")
    size = name_effect_size(pairs)
    print(f"  {size['pairs_with_both_medians']:,} pairs with both medians; median changes "
          f"in {size['share_median_changes']:.1%}; delta mean {size['delta_mean']:+.3f}, "
          f"median {size['delta_median']:+.2f}, sd {size['delta_sd']:.3f}")  # fmt: skip
    print(f"  delta distribution: {size['delta_distribution']}")
    print(f"\n== Name effect: shape, median ~ masked + entity + outlet "
          f"(bar: |beta| < {SLOPE_MAX} and 95 % CI contains 0)")  # fmt: skip
    reg = fe_regression(pairs)
    print(f"  beta_masked = {reg['beta_masked']:+.4f} (SE {reg['se']:.4f}, 95 % CI "
          f"{reg['ci95'][0]:+.4f} to {reg['ci95'][1]:+.4f}), {reg['n_obs']:,} obs, "
          f"{reg['n_pairs_clusters']:,} pair clusters -> {verdict(reg['pass'])}")  # fmt: skip
    out["name_effect"] = {"size": size, "regression": reg}

    print("\n== Name effect by camp: mean delta_median, 95 % bootstrap CI "
          "(bar: a camp whose CI excludes the others' is named)")  # fmt: skip
    by_camp = {}
    d = pairs.dropna(subset=["delta_median"])
    for camp, g in d.groupby("camp"):
        x = g["delta_median"].astype(float).to_numpy()
        rest = d.loc[d["camp"] != camp, "delta_median"].astype(float).to_numpy()
        ci, ci_rest = boot_mean(x, rng), boot_mean(rest, rng)
        apart = bool(ci[0] > ci_rest[1] or ci[1] < ci_rest[0])
        by_camp[camp] = {"n": int(len(x)), "mean": float(x.mean()), "ci95": list(ci),
                         "others_mean": float(rest.mean()), "others_ci95": list(ci_rest),
                         "named": apart}  # fmt: skip
        print(f"  {camp:8} n={len(x):5,} mean {x.mean():+.3f} [{ci[0]:+.3f}, {ci[1]:+.3f}]"
              f"  others {rest.mean():+.3f} [{ci_rest[0]:+.3f}, {ci_rest[1]:+.3f}]"
              f"{'  -> NAMED' if apart else ''}")  # fmt: skip
    out["name_effect"]["by_camp"] = by_camp

    # ---- leakage -----------------------------------------------------------
    print("\n== Leakage (reported)")
    masked_rows = main_calls[main_calls["condition"] == "masked"]
    leak_share = float((masked_rows["leak_count"].fillna(0) > 0).mean())
    leaky = pairs["m_leak_count"].fillna(0) > 0
    clean = pairs[~leaky]
    size_c, reg_c = name_effect_size(clean), fe_regression(clean)
    print(f"  masked rows with leak_count > 0: {leak_share:.2%} "
          f"({int(leaky.sum())} pairs)")  # fmt: skip
    print(f"  without them: median changes in {size_c['share_median_changes']:.1%}, "
          f"delta mean {size_c['delta_mean']:+.3f}; beta_masked "
          f"{reg_c['beta_masked']:+.4f} [{reg_c['ci95'][0]:+.4f}, {reg_c['ci95'][1]:+.4f}]"
          f" -> {verdict(reg_c['pass'])}")  # fmt: skip
    out["leakage"] = {"masked_rows_share": leak_share, "pairs": int(leaky.sum()),
                      "size_without": size_c, "regression_without": reg_c}  # fmt: skip

    # ---- go / no-go --------------------------------------------------------
    go = agreement["use_bar_pass"] and reg["pass"]
    out["go"] = {"agreement_bar": agreement["use_bar_pass"], "slope_bar": reg["pass"],
                 "tone_may_weight_graph": bool(go)}  # fmt: skip
    print(f"\n== Go / no-go: agreement {verdict(agreement['use_bar_pass'])}, "
          f"slope {verdict(reg['pass'])} -> tone "
          f"{'MAY' if go else 'may NOT'} weight the graph")  # fmt: skip
    OUT.write_text(json.dumps(out, indent=2, default=float))
    print(f"\nwritten {OUT}")


if __name__ == "__main__":
    main()
