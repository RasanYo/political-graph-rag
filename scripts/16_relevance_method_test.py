"""Relevance-method test on A-631 (DE): which method tells "about the vote" well enough?

    .venv/bin/python scripts/16_relevance_method_test.py

Spec, fixed before any method was run: docs/relevance_method_test_spec.md.
Fetches the 1,086 articles from the private bucket (sha256 and row count
checked), runs M0 (old Haiku label), M1 (keyword rule), M2 (bge-m3 cosine,
threshold by 5-fold CV) and M3 (Haiku on the full text), computes every metric
of the spec and applies the bar and the verdict rule as written.

M3 needs ANTHROPIC_API_KEY. Without it, M3 is recorded as not run, and the
verdict says whether that leaves it open: the verdict rule takes the cheapest
sufficient method in the order M1 < M2 < M3, so a sufficient M1 or M2 settles it.

Writes data/out/relevance_method_test.json and
data/out/relevance_method_test_labels.parquet. No article text leaves the
gitignored cache in data/interim/; nothing printed here contains any.

Interpretations the spec leaves open, fixed here before any result was read,
and repeated in the JSON under `interpretations`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import time
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from dotenv import load_dotenv
from sklearn.metrics import roc_auc_score
from sklearn.model_selection import StratifiedKFold

from mediapos.config import DATA_INTERIM, DATA_OUT
from mediapos.manifest import sha256_file
from mediapos.preprocess import VOTE
from mediapos.relevance import LABEL_FORMAT, SYSTEM
from mediapos.relevance import MODEL as HAIKU_MODEL
from mediapos.relevance_test_inputs import (
    DATA_FILE,
    MANIFEST_FILE,
    fetch_relevance_test_inputs,
)

SEED = 0
CACHE = DATA_INTERIM / "relevance_method_test"
OUT_JSON = DATA_OUT / "relevance_method_test.json"
OUT_LABELS = DATA_OUT / "relevance_method_test_labels.parquet"

# ---------------------------------------------------------- fixed by spec ----

POSITIVE_TIERS = ("A_main", "A_headline_only", "B_important", "C_side")
NEGATIVE_TIERS = ("D_framework", "D_passing", "D_roundup", "E_page")
WEAK_TIER = "A_headline_only"
EXPECTED = {"gold": 473, "pos": 343, "neg": 130, "strong_pos": 121, "strong_neg": 130}

M1_HEAD_CHARS = 500
M1_MIN_MENTIONS = 3
M1_INFO_K = range(1, 7)

M2_MODEL = "BAAI/bge-m3"
M2_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"  # pinned at first download
M2_MAX_SEQ = 2048
M2_FOLDS = 5
M2_REFERENCE = (
    "Die Begrenzungsinitiative (Kündigungsinitiative) der SVP, «Für eine massvolle "
    "Zuwanderung», über die am 27. September 2020 abgestimmt wurde: die "
    "Abstimmungskampagne, ihre Akteure und Argumente, das Ergebnis, und die "
    "Personenfreizügigkeit mit der EU, soweit sie diese Abstimmung betrifft."
)

M3_MODEL = HAIKU_MODEL  # claude-haiku-5-5, as in mediapos.relevance
M3_COST_CAP_USD = 2.0
M3_PRICE_PER_MTOK = {"in": 0.10, "out": 0.50}  # list price used by relevance.cost
M3_CONCURRENCY = 10
M3_PROMPT_SHA = hashlib.sha256(
    json.dumps([M3_MODEL, SYSTEM, LABEL_FORMAT, "full_body"]).encode()
).hexdigest()[:12]
M3_CACHE = CACHE / "m3_labels.jsonl"

BOOTSTRAP = 2_000
MIN_OUTLET_GOLD = 20
BAR = {
    "precision": 0.85,
    "recall": 0.85,
    "count_error": 0.10,
    "outlet_count_error": 0.25,
}
VERDICT_ORDER = ("M1", "M2", "M3")

LIMITS = (
    "One vote (A-631), German only, 2020 only. The gold set is conditioned on the "
    "old Haiku label: it covers only the 473 articles Haiku labelled related, so "
    "recall among the 613 unreviewed articles cannot be measured here."
)

INTERPRETATIONS = {
    "weekly_curve": "ISO week of pubtime converted to Europe/Zurich; weeks are those "
    "present in the evaluated set, missing outlet-weeks count 0. r is null when "
    "either series is constant.",
    "outlets": "The 14 outlets are those with >= 20 gold articles on the full gold "
    "set; the same 14 are reported on the strong subset. Count error is null where "
    "an outlet has no gold positive in the evaluated set.",
    "bootstrap": "Articles of the evaluated set resampled with replacement, 2,000 "
    "times, a fresh generator seeded 0 per method and set; 2.5/97.5 percentiles, "
    "resamples with an undefined value dropped.",
    "m2_threshold": "Candidate thresholds are the training-fold scores; positive "
    "iff score >= t; ties in F1 go to the lowest t. Folds are drawn on the full gold "
    "set; strong-subset metrics use the same out-of-fold predictions. The 613 "
    "unreviewed articles use one threshold fitted the same way on all 473 gold "
    "articles (descriptive only).",
    "m2_auc": "ROC AUC of the raw cosine score; no threshold involved.",
    "closest": "If no method is sufficient, the closest is the one failing the "
    "fewest of the four criteria, ties broken by full-gold F1.",
    "m0": "M0 is the reference point only and does not enter the verdict.",
}


# ----------------------------------------------------------------- inputs ----


def load_inputs() -> tuple[pd.DataFrame, dict, dict]:
    articles, manifest = fetch_relevance_test_inputs(CACHE / "inputs")
    hashes = {
        "manifest_sha256": sha256_file(CACHE / "inputs" / MANIFEST_FILE),
        "data_sha256": manifest["files"][DATA_FILE]["sha256"],
        "rows": len(articles),
        "staged_at_commit": manifest.get("git_commit"),
    }
    articles = articles.copy()
    articles["gold"] = articles["action"].map({"keep": True, "remove": False})
    articles["in_gold"] = articles["action"].notna()
    articles["strong"] = articles["in_gold"] & (articles["tier"] != WEAK_TIER)
    gold = articles[articles["in_gold"]]
    assert set(gold.loc[gold["gold"], "tier"]) <= set(POSITIVE_TIERS)
    assert set(gold.loc[~gold["gold"].astype(bool), "tier"]) <= set(NEGATIVE_TIERS)
    strong = articles[articles["strong"]]
    got = {
        "gold": len(gold),
        "pos": int(gold["gold"].sum()),
        "neg": int((~gold["gold"].astype(bool)).sum()),
        "strong_pos": int(strong["gold"].sum()),
        "strong_neg": int((~strong["gold"].astype(bool)).sum()),
    }
    assert got == EXPECTED, got
    assert (articles["in_gold"] == (articles["haiku_label"] == "related")).all()
    return articles, manifest, hashes


# ---------------------------------------------------------------- methods ----


def run_m0(articles: pd.DataFrame) -> pd.Series:
    return articles["haiku_label"] == "related"


def run_m1(articles: pd.DataFrame) -> pd.DataFrame:
    lead = articles["body"].map(lambda b: bool(VOTE.search(b[:M1_HEAD_CHARS])))
    many = articles["n_vote_mentions"] >= M1_MIN_MENTIONS
    head = articles["vote_in_head"].astype(bool)
    return pd.DataFrame(
        {
            "m1_vote_in_head": head,
            "m1_vote_in_lead": lead,
            "m1_mentions_ge3": many,
            "m1": head | lead | many,
        }
    )


def m2_embeddings(articles: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """Normalized bge-m3 vectors of every `text` and of the reference, cached."""
    path = CACHE / f"m2_{M2_REVISION[:12]}_{M2_MAX_SEQ}.npz"
    if path.exists():
        cached = np.load(path, allow_pickle=False)
        if list(cached["ids"]) == list(articles["id"]):
            return cached["docs"], cached["ref"]
    import torch
    from sentence_transformers import SentenceTransformer

    torch.manual_seed(SEED)
    model = SentenceTransformer(M2_MODEL, revision=M2_REVISION, device="cpu")
    model.max_seq_length = M2_MAX_SEQ
    model.eval()
    ref = model.encode([M2_REFERENCE], normalize_embeddings=True)[0]
    docs = model.encode(
        articles["text"].tolist(),
        batch_size=4,
        normalize_embeddings=True,
        show_progress_bar=True,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez(path, ids=np.array(articles["id"], dtype=str), docs=docs, ref=ref)
    return docs, ref


def best_threshold(scores: np.ndarray, y: np.ndarray) -> float:
    """The training score that maximises F1 of `score >= t`; lowest t on ties."""
    best_t, best_f1 = None, -1.0
    for t in np.unique(scores):  # ascending, so the first maximum is the lowest t
        pred = scores >= t
        tp = int((pred & y).sum())
        f1 = 2 * tp / (pred.sum() + y.sum()) if pred.sum() + y.sum() else 0.0
        if f1 > best_f1:
            best_t, best_f1 = float(t), f1
    return best_t


def run_m2(articles: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    docs, ref = m2_embeddings(articles)
    score = docs @ ref
    out = pd.DataFrame({"m2_score": score}, index=articles.index)
    gold_idx = articles.index[articles["in_gold"]]
    y = articles.loc[gold_idx, "gold"].astype(bool).to_numpy()
    s = score[articles["in_gold"].to_numpy()]
    folds = StratifiedKFold(n_splits=M2_FOLDS, shuffle=True, random_state=SEED)
    oof = np.zeros(len(gold_idx), dtype=bool)
    fold_of = np.zeros(len(gold_idx), dtype=int)
    thresholds = []
    for k, (train, test) in enumerate(folds.split(s, y)):
        t = best_threshold(s[train], y[train])
        thresholds.append(t)
        oof[test] = s[test] >= t
        fold_of[test] = k
    out["m2_fold"] = pd.Series(fold_of, index=gold_idx).astype("Int64")
    out["m2_oof"] = pd.Series(oof, index=gold_idx).astype("boolean")
    full_t = best_threshold(s, y)
    out["m2_full_threshold"] = score >= full_t
    # The method's prediction: out-of-fold on the gold set, full threshold elsewhere.
    out["m2"] = out["m2_oof"].fillna(pd.Series(score >= full_t, index=articles.index))
    strong = articles.loc[gold_idx, "strong"].to_numpy()
    info = {
        "fold_thresholds": thresholds,
        "full_gold_threshold": full_t,
        "roc_auc_full": float(roc_auc_score(y, s)),
        "roc_auc_strong": float(roc_auc_score(y[strong], s[strong])),
    }
    return out, info


def m3_message(row: pd.Series) -> str:
    return f"Headline: {row['head']}\nSubhead: {row['subhead']}\n\n{row['body']}"


def m3_cached() -> dict[str, dict]:
    if not M3_CACHE.exists():
        return {}
    rows = (json.loads(line) for line in M3_CACHE.read_text().splitlines() if line)
    return {r["id"]: r for r in rows if r["prompt_sha"] == M3_PROMPT_SHA}


def m3_cost(rows) -> float:
    rows = list(rows)
    return (
        sum(r["input_tokens"] for r in rows) / 1e6 * M3_PRICE_PER_MTOK["in"]
        + sum(r["output_tokens"] for r in rows) / 1e6 * M3_PRICE_PER_MTOK["out"]
    )


async def m3_label_missing(articles: pd.DataFrame) -> dict:
    import anthropic

    cached = m3_cached()
    todo = articles[~articles["id"].isin(cached)]
    spent = {"usd": m3_cost(cached.values()), "stopped_at_cap": False}
    errors: list[str] = []
    if todo.empty:
        return {"errors": errors, **spent}
    gate = asyncio.Semaphore(M3_CONCURRENCY)
    M3_CACHE.parent.mkdir(parents=True, exist_ok=True)

    async def one(client, row, sink):
        async with gate:
            if spent["usd"] > M3_COST_CAP_USD:
                spent["stopped_at_cap"] = True
                return
            try:
                r = await client.messages.create(
                    model=M3_MODEL,
                    max_tokens=64,
                    thinking={"type": "disabled"},
                    output_config={"effort": "low", "format": LABEL_FORMAT},
                    system=SYSTEM,
                    messages=[{"role": "user", "content": m3_message(row)}],
                )
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                errors.append(f"{row['id']}: {type(e).__name__}")
                return
        if r.stop_reason != "end_turn":
            errors.append(f"{row['id']}: stop_reason={r.stop_reason}")
            return
        text = next(b.text for b in r.content if b.type == "text")
        rec = {
            "id": row["id"],
            "label": json.loads(text)["label"],
            "model": M3_MODEL,
            "prompt_sha": M3_PROMPT_SHA,
            "input_tokens": r.usage.input_tokens,
            "output_tokens": r.usage.output_tokens,
        }
        spent["usd"] += m3_cost([rec])
        sink.write(json.dumps(rec) + "\n")
        sink.flush()

    async with anthropic.AsyncAnthropic() as client:
        with M3_CACHE.open("a") as sink:
            async with asyncio.TaskGroup() as tg:
                for _, row in todo.iterrows():
                    tg.create_task(one(client, row, sink))
    return {"errors": errors, **spent}


def run_m3(articles: pd.DataFrame) -> tuple[pd.Series | None, dict]:
    load_dotenv()
    if not os.environ.get("ANTHROPIC_API_KEY"):
        cached = m3_cached()
        if len(cached) < len(articles):
            return None, {
                "status": "not_run",
                "reason": "ANTHROPIC_API_KEY not set in this environment",
                "cached_labels": len(cached),
            }
        run = {"errors": [], "usd": m3_cost(cached.values()), "stopped_at_cap": False}
    else:
        run = asyncio.run(m3_label_missing(articles))
    cached = m3_cached()
    label = articles["id"].map({i: r["label"] for i, r in cached.items()})
    info = {
        "status": "complete" if label.notna().all() else "incomplete",
        "labelled": int(label.notna().sum()),
        "cost_usd": round(m3_cost(cached.values()), 4),
        "stopped_at_cap": run["stopped_at_cap"],
        "errors": run["errors"][:50],
        "n_errors": len(run["errors"]),
    }
    if info["status"] != "complete":
        return None, info
    return label == "related", info


# ---------------------------------------------------------------- metrics ----


def prf(y: np.ndarray, p: np.ndarray) -> tuple[float, float, float]:
    tp = int((y & p).sum())
    prec = tp / p.sum() if p.sum() else np.nan
    rec = tp / y.sum() if y.sum() else np.nan
    f1 = 2 * tp / (p.sum() + y.sum()) if (p.sum() + y.sum()) else np.nan
    return prec, rec, f1


def bootstrap_ci(y: np.ndarray, p: np.ndarray) -> dict[str, list[float]]:
    rng = np.random.default_rng(SEED)
    n = len(y)
    draws = np.array([prf(y[i], p[i]) for i in rng.integers(0, n, (BOOTSTRAP, n))])
    return {
        name: [
            float(np.nanpercentile(draws[:, j], 2.5)),
            float(np.nanpercentile(draws[:, j], 97.5)),
        ]
        for j, name in enumerate(("precision", "recall", "f1"))
    }


def count_error(y: np.ndarray, p: np.ndarray) -> float | None:
    return float((p.sum() - y.sum()) / y.sum()) if y.sum() else None


def pearson(a: np.ndarray, b: np.ndarray) -> float | None:
    if len(a) < 2 or a.std() == 0 or b.std() == 0:
        return None
    return float(np.corrcoef(a, b)[0, 1])


def weekly_r(frame: pd.DataFrame, pred: str) -> float | None:
    weeks = sorted(frame["week"].unique())
    g = (
        frame[frame["gold"].astype(bool)]
        .groupby("week")
        .size()
        .reindex(weeks, fill_value=0)
    )
    q = (
        frame[frame[pred].astype(bool)]
        .groupby("week")
        .size()
        .reindex(weeks, fill_value=0)
    )
    return pearson(g.to_numpy(float), q.to_numpy(float))


def clean(x):
    return None if x is None or (isinstance(x, float) and np.isnan(x)) else x


def evaluate(frame: pd.DataFrame, pred: str, outlets: list[str]) -> dict:
    y = frame["gold"].astype(bool).to_numpy()
    p = frame[pred].astype(bool).to_numpy()
    prec, rec, f1 = prf(y, p)
    weeks = sorted(frame["week"].unique())
    per_outlet = {}
    for code in outlets:
        sub = frame[frame["medium_code"] == code]
        ys, ps = sub["gold"].astype(bool).to_numpy(), sub[pred].astype(bool).to_numpy()
        sub_w = sub.assign(week=pd.Categorical(sub["week"], categories=weeks))
        g = (
            sub_w[ys]
            .groupby("week", observed=False)
            .size()
            .reindex(weeks, fill_value=0)
        )
        q = (
            sub_w[ps]
            .groupby("week", observed=False)
            .size()
            .reindex(weeks, fill_value=0)
        )
        per_outlet[code] = {
            "n_gold": len(sub),
            "gold_pos": int(ys.sum()),
            "pred_pos": int(ps.sum()),
            "count_error": count_error(ys, ps),
            "weekly_r": pearson(g.to_numpy(float), q.to_numpy(float)),
        }
    return {
        "n": len(frame),
        "gold_pos": int(y.sum()),
        "pred_pos": int(p.sum()),
        "tp": int((y & p).sum()),
        "precision": clean(prec),
        "recall": clean(rec),
        "f1": clean(f1),
        "ci95": bootstrap_ci(y, p),
        "count_error": count_error(y, p),
        "weekly_r": weekly_r(frame, pred),
        "per_outlet": per_outlet,
    }


def bar_check(full: dict) -> dict:
    outlet_errors = {k: v["count_error"] for k, v in full["per_outlet"].items()}
    failing = [
        k
        for k, e in outlet_errors.items()
        if e is None or abs(e) > BAR["outlet_count_error"]
    ]
    crit = {
        "precision_ge_0.85": full["precision"] is not None
        and full["precision"] >= BAR["precision"],
        "recall_ge_0.85": full["recall"] is not None
        and full["recall"] >= BAR["recall"],
        "abs_count_error_le_0.10": abs(full["count_error"]) <= BAR["count_error"],
        "every_outlet_abs_count_error_le_0.25": not failing,
    }
    return {
        "criteria": crit,
        "outlets_failing": failing,
        "sufficient": all(crit.values()),
    }


def strong_caveat(strong: dict) -> dict:
    return {
        "precision_ge_0.85": strong["precision"] is not None
        and strong["precision"] >= BAR["precision"],
        "recall_ge_0.85": strong["recall"] is not None
        and strong["recall"] >= BAR["recall"],
    }


def verdict(results: dict, m3_info: dict) -> dict:
    for name in VERDICT_ORDER:
        if name not in results:
            # An unrun method blocks the verdict only if no cheaper one passed.
            return {
                "status": "incomplete",
                "winner": None,
                "text": f"No method before {name} is sufficient and {name} was not run "
                f"({m3_info.get('reason', m3_info.get('status'))}); the verdict is open.",
                **closest(results),
            }
        r = results[name]
        if r["bar"]["sufficient"]:
            caveat = r["strong_subset_check"]
            weak = [k for k, ok in caveat.items() if not ok]
            text = f"{name} is sufficient (cheapest in order M1 < M2 < M3)."
            if weak:
                text += (
                    f" It fails {', '.join(weak)} on the strong subset: its pass rests "
                    "on headline-only verdicts."
                )
            return {
                "status": "decided",
                "winner": name,
                "strong_subset_failures": weak,
                "text": text,
            }
    c = closest(results)
    return {
        "status": "decided",
        "winner": None,
        "text": f"None sufficient. Closest: {c['closest']}, failing {', '.join(c['closest_failed'])}.",
        **c,
    }


def closest(results: dict) -> dict:
    ranked = sorted(
        (n for n in VERDICT_ORDER if n in results),
        key=lambda n: (
            sum(not ok for ok in results[n]["bar"]["criteria"].values()),
            -(results[n]["full"]["f1"] or 0),
        ),
    )
    if not ranked:
        return {"closest": None, "closest_failed": []}
    best = ranked[0]
    return {
        "closest": best,
        "closest_failed": [
            k for k, ok in results[best]["bar"]["criteria"].items() if not ok
        ],
    }


# ------------------------------------------------------------------- main ----


def main() -> None:
    started = time.time()
    random.seed(SEED)
    np.random.seed(SEED)
    articles, manifest, hashes = load_inputs()
    articles["week"] = (
        articles["pubtime"].dt.tz_convert("Europe/Zurich").dt.strftime("%G-W%V")
    )
    print(f"inputs: {hashes['rows']} rows, sha256 {hashes['data_sha256'][:12]} ok")

    labels = articles[
        ["id", "medium_code", "pubtime", "week", "haiku_label", "tier", "action",
         "gold", "in_gold", "strong", "n_vote_mentions", "vote_in_head"]
    ].copy()  # fmt: skip
    labels["m0"] = run_m0(articles)
    labels = labels.join(run_m1(articles))
    for k in M1_INFO_K:
        labels[f"m1_info_k{k}"] = articles["n_vote_mentions"] >= k
    print("M0, M1 done")

    t0 = time.time()
    m2, m2_info = run_m2(articles)
    labels = labels.join(m2)
    m2_info["runtime_s"] = round(time.time() - t0, 1)
    print(f"M2 done: AUC {m2_info['roc_auc_full']:.3f}")

    t0 = time.time()
    m3, m3_info = run_m3(articles)
    m3_info["runtime_s"] = round(time.time() - t0, 1)
    if m3 is not None:
        labels["m3"] = m3
    print(f"M3: {m3_info['status']}")

    gold = labels[labels["in_gold"]].copy()
    strong = labels[labels["strong"]].copy()
    unreviewed = labels[~labels["in_gold"]]
    counts = gold["medium_code"].value_counts()
    outlets = sorted(counts[counts >= MIN_OUTLET_GOLD].index)
    assert len(outlets) == 14, outlets

    methods = {"M0": "m0", "M1": "m1", "M2": "m2"} | (
        {"M3": "m3"} if m3 is not None else {}
    )
    results = {}
    for name, col in methods.items():
        full = evaluate(gold, col, outlets)
        strong_r = evaluate(strong, col, outlets)
        results[name] = {
            "full": full,
            "strong": strong_r,
            "unreviewed_pred_pos": int(unreviewed[col].astype(bool).sum()),
            "bar": bar_check(full),
            "strong_subset_check": strong_caveat(strong_r),
        }
    m1_info = {
        f"k{k}": {
            "full": dict(zip(("precision", "recall", "f1"), map(clean, prf(
                gold["gold"].astype(bool).to_numpy(), gold[f"m1_info_k{k}"].to_numpy())), strict=True)),
            "strong": dict(zip(("precision", "recall", "f1"), map(clean, prf(
                strong["gold"].astype(bool).to_numpy(), strong[f"m1_info_k{k}"].to_numpy())), strict=True)),
        }
        for k in M1_INFO_K
    }  # fmt: skip
    ranked = {n: r for n, r in results.items() if n != "M0"}
    decision = verdict(ranked, m3_info)

    report = {
        "spec": "docs/relevance_method_test_spec.md",
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "limits": LIMITS,
        "config": {
            "seed": SEED,
            "bootstrap_resamples": BOOTSTRAP,
            "min_outlet_gold": MIN_OUTLET_GOLD,
            "outlets": outlets,
            "bar": BAR,
            "verdict_order": list(VERDICT_ORDER),
            "m1": {"lead_chars": M1_HEAD_CHARS, "min_mentions": M1_MIN_MENTIONS},
            "m2": {
                "model": M2_MODEL,
                "revision": M2_REVISION,
                "max_seq_length": M2_MAX_SEQ,
                "normalized": True,
                "folds": M2_FOLDS,
                "reference_sha256": hashlib.sha256(M2_REFERENCE.encode()).hexdigest(),
            },
            "m3": {
                "model": M3_MODEL,
                "prompt_sha": M3_PROMPT_SHA,
                "system_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
                "thinking": "disabled",
                "effort": "low",
                "body": "full, no truncation",
                "cost_cap_usd": M3_COST_CAP_USD,
                "price_per_mtok": M3_PRICE_PER_MTOK,
            },
        },
        "interpretations": INTERPRETATIONS,
        "input": hashes,
        "gold": {
            "n": len(gold),
            "pos": int(gold["gold"].sum()),
            "strong_n": len(strong),
            "strong_pos": int(strong["gold"].sum()),
            "unreviewed_n": len(unreviewed),
        },
        "results": results,
        "m1_info_mentions_ge_k": m1_info,
        "m2_info": m2_info,
        "m3_info": m3_info,
        "verdict": decision,
        "cost_usd": m3_info.get("cost_usd", 0.0),
        "runtime_s": round(time.time() - started, 1),
    }
    DATA_OUT.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=lambda o: o.item())
        + "\n"
    )
    labels.drop(columns=["week"]).to_parquet(OUT_LABELS, index=False)
    assert not {"head", "subhead", "body", "text", "captions", "boxes"} & set(
        labels.columns
    )

    for name, r in results.items():
        f, s = r["full"], r["strong"]
        print(
            f"{name}: P {f['precision']:.3f} R {f['recall']:.3f} F1 {f['f1']:.3f} "
            f"err {f['count_error']:+.3f} r_week {f['weekly_r']} | strong P "
            f"{s['precision']:.3f} R {s['recall']:.3f} | unreviewed+ {r['unreviewed_pred_pos']} "
            f"| sufficient {r['bar']['sufficient']} fails {r['bar']['outlets_failing']}"
        )
    print("verdict:", decision["text"])


if __name__ == "__main__":
    main()
