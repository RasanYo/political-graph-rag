"""Vote filter: keep the articles whose main subject is a federal vote.

    .venv/bin/python -u scripts/20_vote_filter.py stage1
    .venv/bin/python -u scripts/20_vote_filter.py gate
    .venv/bin/python -u scripts/20_vote_filter.py dev --version N
    .venv/bin/python -u scripts/20_vote_filter.py freeze --version N
    .venv/bin/python -u scripts/20_vote_filter.py test
    .venv/bin/python -u scripts/20_vote_filter.py probe
    .venv/bin/python -u scripts/20_vote_filter.py full
    .venv/bin/python -u scripts/20_vote_filter.py v2
    .venv/bin/python -u scripts/20_vote_filter.py report

Spec: docs/vote_filter_spec.md (amendments of 2026-12-04 included). The phases
run in the spec's order; each one refuses to run before the one it depends on.
Every LLM label is cached in data/interim/vote_filter/labels.jsonl, so a rerun
of any phase costs nothing for labels already made. State and results go to
data/out/vote_filter.json; labels (no text) to data/out/vote_filter_labels.parquet.

Interpretations the spec leaves open are fixed in INTERPRETATIONS below, before
any stage-2 result, and copied into the JSON.

No article text is printed, logged or written outside the gitignored cache.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from dotenv import load_dotenv
from scipy.stats import spearmanr
from sklearn.metrics import cohen_kappa_score
from sklearn.model_selection import train_test_split

from mediapos import vote_filter as vf
from mediapos.config import DATA_INTERIM, DATA_OUT, DATA_RAW, REPO_ROOT
from mediapos.manifest import sha256_file

SEED = 0
SWISSVOTES = DATA_RAW / "swissvotes" / "swissvotes_dataset.csv"
KEYWORDS = DATA_OUT / "vote_keywords.csv"
CORPUS_MANIFEST = DATA_OUT / "continuous_pull_manifest.json"
PARQUET_DIR = REPO_ROOT / "data" / "corpus" / "parquet"
A631_INPUTS = DATA_INTERIM / "relevance_method_test" / "inputs" / "articles.parquet"
WORK = DATA_INTERIM / "vote_filter"
CANDIDATES = WORK / "stage1_candidates.parquet"  # ids and metadata only
OUT_JSON = DATA_OUT / "vote_filter.json"
OUT_LABELS = DATA_OUT / "vote_filter_labels.parquet"
OUT_SPLIT = DATA_OUT / "vote_filter_split.csv"

FROM, TO = "2020-01-01", "2024-12-31"  # amended 2026-12-04, user decision
# The 15 outlets of docs/outlets.md, as Swissdox codes (spliced series both).
OUTLET_CODES = (
    "NZZ TPS TA HEU TDG BLI TLM NNTLM ZWA ZWAO ZWAS ZWSO SRF RTS AZM BAZ WEW WOZ"
).split()
A631_DAY = date(2020, 9, 27)
A631_ANR = "631"

VALIDATION_CAP_USD = 5.0
FULL_CAP_USD = 25.0
WALL_CLOCK_START = datetime(2026, 12, 4, 2, 50, 20, tzinfo=UTC)  # first commit
WALL_CLOCK_MAX_H = 6.0
BAR = {"precision": 0.85, "recall": 0.85, "count_error": 0.10}
MAX_REVISIONS = 3
V2_N = 300
PROBE_SECONDS = 120

# Candidate (model, cut) pairs in the spec, and the ones dropped before any call.
CANDIDATES_ALL = [
    ("deepseek-v4.1-flash-1017", 4000),
    ("deepseek-v4.1-flash-1017", 2000),
    ("gpt-5-nano", 4000),
    ("gpt-5-nano", 2000),
    (vf.HAIKU, 4000),
    (vf.HAIKU, 2000),
]
DROPPED_LICENCE = {
    "deepseek-v4.1-flash-1017": "Swissdox ToU (2026-07-22) clause 4 forbids sending "
    "the data to any LLM without written permission from Swissdox and UZH; the "
    "user confirmed only that the project's use of Anthropic models is known to "
    "them. The terms do not clearly allow a third-party provider through "
    "OpenRouter, so the spec drops this candidate before any call.",
    "gpt-5-nano": "same as deepseek-v4.1-flash-1017",
}
# Mean output tokens assumed by the budget gate, before any call: the answer is
# a two-field JSON object of ~15 tokens; 40 leaves room.
GATE_OUTPUT_TOKENS = 40

INTERPRETATIONS = {
    "keyword_match": "Case-insensitive after NFC normalisation; guillemets and "
    "quotes dropped, apostrophes and dashes unified; a keyword must start a word "
    "and may be followed by letters (inflection, compounds) but not by a digit; "
    "spaces and hyphens in a keyword match any run of spaces and hyphens. "
    "Keywords of both languages are matched against every article.",
    "dates": "pubtime converted to Europe/Zurich; the window is J-56..J+3 "
    "inclusive, on the local calendar date.",
    "duplicates": "An id repeated inside a quarter file is counted once (first "
    "row). Print and online codes, and shared Tamedia copy, are not de-duplicated.",
    "language": "Article language from the Swissdox `language` field; titles in "
    "the prompt are given in that language (German if neither de nor fr).",
    "other_proposal": "Not a model output: one call per (article, voting day) "
    "returns the main proposal; an article with main == Y is `other_proposal` "
    "for every other proposal of that day.",
    "invalid_answers": "An answer that is not valid JSON, names an id not of "
    "that day, or says none without a category counts as not positive for any "
    "proposal; their number is reported.",
    "v1_gold": "Positive iff action == 'keep' (A_headline_only included); "
    "predicted positive iff main == '631'. Count error = (predicted positives - "
    "gold positives) / gold positives. Strong subset excludes A_headline_only.",
    "v1_split": "train_test_split(test_size=0.5, stratify=tier, "
    "random_state=0) on the 473 gold articles sorted by id.",
    "revisions": "Version 0 is the first prompt; at most 3 revisions (versions "
    "1-3). Revisions are written from dev metrics by tier and category only, "
    "without reading any article text.",
    "model_choice": "Candidates passing the bar on the test half, ordered by "
    "projected full-run cost; the cheapest runs the corpus.",
    "v2_sample": "Candidates of voting days other than 2020-09-27, cells = "
    "language x year x (chosen model positive for some proposal or not); equal "
    "allocation, 300 / n_cells per cell, short cells taken whole and the rest "
    "spread over the others by seed 0. Kappa on the exact `main` label "
    "(proposal id / roundup / none) and on the binary 'positive for some "
    "proposal'; positive agreement = 2a / (2a + b + c) on the binary label. "
    "Unweighted: the sample is stratified, not representative.",
    "v2_model": "claude-opus-5-5, effort low, thinking on (it cannot be "
    "disabled on that model), same frozen prompt and the chosen cut.",
    "cost": "List prices; cache reads at 0.1x and cache writes at 1.25x input. "
    "The gate projects without caching (an upper bound).",
}

LIMITS = [
    "The only measured precision and recall come from one vote (A-631), German "
    "only, 2020. For French, other years and other votes, V2 gives model "
    "agreement and V3 an aggregate comparison, not a measured precision.",
    "Recall is measured only among keyword candidates; articles stage 1 misses "
    "are not seen.",
    "Per-outlet error is not measured. Differences in counts between outlets may "
    "partly come from the filter.",
    "The step 3 precision for the report still needs a stratified hand-labelled "
    "sample if the report is to claim one.",
]


# ------------------------------------------------------------------ state ----


def load_state() -> dict[str, Any]:
    if OUT_JSON.exists():
        return json.loads(OUT_JSON.read_text())
    return {}


# Keys an exploratory view shares with the root state (not serialised twice).
SHARED = ("stage1", "frozen", "spend", "gate")
ROOT: dict[str, Any] = {}


def save_state(state: dict[str, Any]) -> None:
    """Write the ROOT state, whichever view (root or exploratory) changed."""
    root = ROOT or state
    root["updated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    root["interpretations"] = INTERPRETATIONS
    root["limits"] = LIMITS
    out = dict(root)
    if "exploratory" in out:
        out["exploratory"] = {
            k: v for k, v in out["exploratory"].items() if k not in SHARED
        }
    OUT_JSON.write_text(
        json.dumps(out, indent=2, ensure_ascii=False, default=str) + "\n"
    )


def need(state: dict, key: str, phase: str) -> Any:
    if key not in state:
        raise SystemExit(f"phase '{phase}' needs '{key}' first")
    return state[key]


def clock_left_s() -> float:
    used = (datetime.now(UTC) - WALL_CLOCK_START).total_seconds()
    return WALL_CLOCK_MAX_H * 3600 - used


def days_and_keywords() -> tuple[list[vf.VotingDay], pd.DataFrame]:
    days = vf.voting_days(SWISSVOTES, FROM, TO)
    kw = pd.read_csv(KEYWORDS, dtype=str)
    return days, kw


def spend(state: dict, budget: str) -> float:
    return sum(r.get("usd", 0.0) for r in state.get("spend", {}).get(budget, []))


def add_spend(state: dict, budget: str, tag: str, stats: vf.RunStats) -> None:
    state.setdefault("spend", {}).setdefault(budget, []).append(
        {"tag": tag, **stats.as_dict()}
    )


# ---------------------------------------------------------------- stage 1 ----


def corpus_files(days: list[vf.VotingDay]) -> dict[str, dict]:
    """Quarter files needed by the windows, checked against the pull manifest."""
    manifest = json.loads(CORPUS_MANIFEST.read_text())
    lo = min(d.window[0] for d in days)
    hi = max(d.window[1] for d in days)
    if date.fromisoformat(manifest["pull_until"]) < hi:
        raise SystemExit(f"corpus ends {manifest['pull_until']}, windows need {hi}")
    files = {}
    for label, q in manifest["quarters"].items():
        qf, qt = date.fromisoformat(q["date_from"]), date.fromisoformat(q["date_to"])
        if qt < lo or qf > hi:
            continue
        files[label] = q
    return files


def _scan_quarter(args: tuple) -> list[dict]:
    path, windows = args  # windows: list of (day_iso, from_iso, to_iso, pattern)
    cols = ["id", "pubtime", "medium_code", "language", "head", "subhead", "body"]
    t = pq.read_table(path, columns=cols, filters=[("medium_code", "in", OUTLET_CODES)])
    df = t.to_pandas().drop_duplicates("id", keep="first")
    local = pd.to_datetime(df["pubtime"], utc=True).dt.tz_convert("Europe/Zurich")
    df["local_date"] = local.dt.date
    out = []
    import re

    for day_iso, f_iso, t_iso, pattern in windows:
        f, to = date.fromisoformat(f_iso), date.fromisoformat(t_iso)
        sub = df[(df["local_date"] >= f) & (df["local_date"] <= to)]
        if sub.empty:
            continue
        rx = re.compile(pattern)
        text = (
            sub["head"].fillna("")
            + "\n"
            + sub["subhead"].fillna("")
            + "\n"
            + sub["body"].fillna("")
        ).map(vf.normalise)
        hit = text.map(lambda s, rx=rx: rx.search(s) is not None)
        for r in sub[hit.values].itertuples():
            out.append(
                {
                    "id": r.id,
                    "voting_day": day_iso,
                    "medium_code": r.medium_code,
                    "pubtime": r.pubtime,
                    "local_date": r.local_date.isoformat(),
                    "language": r.language,
                }
            )
    return out


def phase_stage1(state: dict) -> None:
    days, kw = days_and_keywords()
    files = corpus_files(days)
    checked = {}
    for label, q in sorted(files.items()):
        path = PARQUET_DIR / f"{label}.parquet"
        actual = sha256_file(path)
        if actual != q["parquet_sha256"]:
            raise SystemExit(f"{label}: parquet sha256 differs from the pull manifest")
        checked[label] = actual[:16]
    print(f"{len(checked)} quarter files match the pull manifest", flush=True)

    patterns = {}
    for d in days:
        words = kw.loc[kw["voting_day"] == d.day.isoformat(), "keyword"].tolist()
        patterns[d.day.isoformat()] = vf.keyword_pattern(words).pattern
    tasks = []
    for label, q in sorted(files.items()):
        qf, qt = date.fromisoformat(q["date_from"]), date.fromisoformat(q["date_to"])
        wins = [
            (
                d.day.isoformat(),
                d.window[0].isoformat(),
                d.window[1].isoformat(),
                patterns[d.day.isoformat()],
            )
            for d in days
            if not (d.window[1] < qf or d.window[0] > qt)
        ]
        if wins:
            tasks.append((str(PARQUET_DIR / f"{label}.parquet"), wins))
    t0 = time.monotonic()
    rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=6) as ex:
        for part in ex.map(_scan_quarter, tasks):
            rows += part
    cand = pd.DataFrame(rows)
    WORK.mkdir(parents=True, exist_ok=True)
    cand.to_parquet(CANDIDATES, index=False)

    proposals_of = {d.day.isoformat(): d.ids for d in days}
    by_day_lang = cand.groupby(["voting_day", "language"]).size().unstack(fill_value=0)
    by_day_outlet = (
        cand.groupby(["voting_day", "medium_code"]).size().unstack(fill_value=0)
    )
    # Per vote: a candidate is counted for every proposal of its day whose own
    # keywords match (descriptive; stage 2 decides the main proposal).
    state["stage1"] = {
        "corpus_manifest": str(CORPUS_MANIFEST.relative_to(REPO_ROOT)),
        "corpus_manifest_sha256": sha256_file(CORPUS_MANIFEST),
        "parquet_checked": checked,
        "keywords_sha256": sha256_file(KEYWORDS),
        "outlet_codes": OUTLET_CODES,
        "voting_days": len(days),
        "proposals": sum(len(v) for v in proposals_of.values()),
        "n_candidates": int(len(cand)),
        "n_articles": int(cand["id"].nunique()),
        "by_language": cand["language"].value_counts().to_dict(),
        "by_day_language": by_day_lang.to_dict(orient="index"),
        "by_day_outlet": by_day_outlet.to_dict(orient="index"),
        "seconds": round(time.monotonic() - t0, 1),
    }
    state["stage1"]["by_vote_language_outlet"] = per_vote_counts(cand, days, kw)
    save_state(state)
    print(
        json.dumps(
            {
                k: state["stage1"][k]
                for k in ("n_candidates", "n_articles", "by_language", "seconds")
            }
        )
    )


def per_vote_counts(
    cand: pd.DataFrame, days: list[vf.VotingDay], kw: pd.DataFrame
) -> dict:
    """Candidates per vote x language x outlet, a vote's own keywords only.

    Needs the text again: re-scans only the candidate ids, vote by vote.
    """
    out: dict[str, dict] = {}
    files = corpus_files(days)
    by_q: dict[str, list[vf.VotingDay]] = {}
    for label, q in files.items():
        qf, qt = date.fromisoformat(q["date_from"]), date.fromisoformat(q["date_to"])
        by_q[label] = [d for d in days if not (d.window[1] < qf or d.window[0] > qt)]
    tasks = []
    for label, ds in sorted(by_q.items()):
        sub = cand[cand["voting_day"].isin([d.day.isoformat() for d in ds])]
        if sub.empty:
            continue
        pats = {}
        for d in ds:
            for anr in d.ids:
                words = kw.loc[
                    (kw["voting_day"] == d.day.isoformat()) & (kw["anr"] == anr),
                    "keyword",
                ]
                pats[(d.day.isoformat(), anr)] = vf.keyword_pattern(
                    words.tolist()
                ).pattern
        tasks.append(
            (
                str(PARQUET_DIR / f"{label}.parquet"),
                sub[["id", "voting_day"]].values.tolist(),
                pats,
            )
        )
    rows = []
    with ProcessPoolExecutor(max_workers=6) as ex:
        for part in ex.map(_vote_hits, tasks):
            rows += part
    hits = pd.DataFrame(rows, columns=["id", "voting_day", "anr"]).drop_duplicates()
    hits = hits.merge(
        cand[["id", "voting_day", "language", "medium_code"]].drop_duplicates(
            ["id", "voting_day"]
        ),
        on=["id", "voting_day"],
    )
    for (anr, lang, code), n in (
        hits.groupby(["anr", "language", "medium_code"]).size().items()
    ):
        out.setdefault(anr, {}).setdefault(lang, {})[code] = int(n)
    return out


def _vote_hits(args: tuple) -> list[tuple]:
    import re

    path, pairs, pats = args
    ids = {p[0] for p in pairs}
    t = pq.read_table(
        path,
        columns=["id", "head", "subhead", "body"],
        filters=[("id", "in", list(ids))],
    )
    df = t.to_pandas().drop_duplicates("id").set_index("id")
    comp = {k: re.compile(v) for k, v in pats.items()}
    out = []
    for aid, day in pairs:
        if aid not in df.index:
            continue
        r = df.loc[aid]
        s = vf.normalise(f"{r['head'] or ''}\n{r['subhead'] or ''}\n{r['body'] or ''}")
        for (d, anr), rx in comp.items():
            if d == day and rx.search(s):
                out.append((aid, day, anr))
    return out


# ------------------------------------------------------------------- A-631 ----


def a631() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """The 473 gold articles, split once 50/50 by tier with seed 0."""
    a = pd.read_parquet(A631_INPUTS)
    gold = a[a["action"].notna()].sort_values("id").reset_index(drop=True)
    assert len(gold) == 473, len(gold)
    gold["gold"] = gold["action"] == "keep"
    gold["strong"] = gold["tier"] != "A_headline_only"
    if OUT_SPLIT.exists():
        split = pd.read_csv(OUT_SPLIT, dtype=str)
    else:
        dev, test = train_test_split(
            gold["id"], test_size=0.5, stratify=gold["tier"], random_state=SEED
        )
        split = pd.DataFrame(
            {
                "id": list(dev) + list(test),
                "half": ["dev"] * len(dev) + ["test"] * len(test),
            }
        )
        split = split.sort_values("id").reset_index(drop=True)
        split.to_csv(OUT_SPLIT, index=False)
    gold = gold.merge(split, on="id")
    return gold, gold[gold["half"] == "dev"], gold[gold["half"] == "test"]


def a631_day() -> vf.VotingDay:
    days, _ = days_and_keywords()
    return next(d for d in days if d.day == A631_DAY)


def a631_jobs(frame: pd.DataFrame) -> list[vf.Job]:
    day = a631_day()
    return [
        vf.Job(str(r.id), day, "de", r.head or "", r.subhead or "", r.body or "")
        for r in frame.itertuples()
    ]


def v1_metrics(frame: pd.DataFrame, labels: pd.DataFrame) -> dict[str, Any]:
    m = frame.merge(labels[["id", "main", "category", "valid"]], on="id", how="left")
    missing = int(m["main"].isna().sum())
    m["pred"] = m["main"] == A631_ANR

    def block(x: pd.DataFrame) -> dict[str, Any]:
        tp = int((x["pred"] & x["gold"]).sum())
        fp = int((x["pred"] & ~x["gold"]).sum())
        fn = int((~x["pred"] & x["gold"]).sum())
        npos = tp + fn
        prec = tp / (tp + fp) if tp + fp else None
        rec = tp / npos if npos else None
        cerr = ((tp + fp) - npos) / npos if npos else None
        return {
            "n": len(x),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": prec,
            "recall": rec,
            "count_error": cerr,
        }

    out = {"all": block(m), "strong": block(m[m["strong"]]), "missing_labels": missing}
    out["invalid"] = int((m["valid"] == False).sum())  # noqa: E712
    # Where the errors are: predicted label by tier (no text).
    out["by_tier"] = {
        tier: dict(
            Counter(
                np.where(
                    g["pred"],
                    "pos_631",
                    g["main"]
                    .fillna("missing")
                    .map(
                        lambda s: (
                            s
                            if s in ("roundup", "none", "invalid", "missing")
                            else "other_id"
                        )
                    ),
                )
            )
        )
        for tier, g in m.groupby("tier")
    }
    out["category_by_tier"] = {
        tier: dict(Counter(g["category"].fillna("null")))
        for tier, g in m.groupby("tier")
    }
    out["per_outlet_count_error"] = {}
    for code, g in m.groupby("medium_code"):
        npos = int(g["gold"].sum())
        if npos:
            out["per_outlet_count_error"][code] = {
                "n": len(g), "gold_pos": npos, "pred_pos": int(g["pred"].sum()),
                "count_error": (int(g["pred"].sum()) - npos) / npos,
            }  # fmt: skip
    return out


def passes(metrics: dict) -> dict[str, bool]:
    a = metrics["all"]
    return {
        "precision": a["precision"] is not None and a["precision"] >= BAR["precision"],
        "recall": a["recall"] is not None and a["recall"] >= BAR["recall"],
        "count_error": a["count_error"] is not None
        and abs(a["count_error"]) <= BAR["count_error"],
    }


# ------------------------------------------------------------------ phases ----


def phase_gate(state: dict) -> None:
    """Projected full-run cost per candidate, before any validation call."""
    import anthropic

    s1 = need(state, "stage1", "gate")
    _, dev, _ = a631()
    jobs = a631_jobs(dev)
    client = anthropic.Anthropic()
    mean_in = {}
    for cut in vf.CUTS:
        toks = []
        for j in jobs:
            msg = vf.user_message(j.day, j.language, j.head, j.subhead, j.body, cut)
            p = vf.request_params(vf.HAIKU, vf.SYSTEM, msg)
            r = client.messages.count_tokens(
                model=vf.HAIKU,
                system=p["system"],
                messages=p["messages"],
                output_config={"format": vf.LABEL_SCHEMA},
            )
            toks.append(r.input_tokens)
        mean_in[cut] = float(np.mean(toks))
        print(
            f"cut {cut}: mean input tokens {mean_in[cut]:.0f} on {len(toks)} dev articles",
            flush=True,
        )
    n = s1["n_candidates"]
    rows = []
    for model, cut in CANDIDATES_ALL:
        if model in DROPPED_LICENCE:
            rows.append({"model": model, "cut": cut, "status": "dropped_licence", "projected_usd": None,
                         "reason": DROPPED_LICENCE[model]})  # fmt: skip
            continue
        p = vf.PRICES[model]
        usd = n * (mean_in[cut] * p["in"] + GATE_OUTPUT_TOKENS * p["out"]) / 1e6
        rows.append({"model": model, "cut": cut, "projected_usd": round(usd, 2),
                     "status": "kept" if usd <= FULL_CAP_USD else "dropped_budget",
                     "mean_input_tokens_dev": round(mean_in[cut], 1)})  # fmt: skip
    state["gate"] = {
        "n_candidates": n,
        "output_tokens_assumed": GATE_OUTPUT_TOKENS,
        "token_count_model": vf.HAIKU,
        "prompt_hash_counted": vf.prompt_hash(),
        "note": "Mean input tokens are counted with the version-0 prompt on the dev "
        "half (count_tokens, free). The gate is not re-run after the prompt "
        "changes; the frozen prompt's tokens are reported beside it.",
        "candidates": rows,
    }
    save_state(state)
    for r in rows:
        print(r["model"], r["cut"], r["status"], r.get("projected_usd"))


def system_for(version: int) -> str:
    return vf.PROMPT_VERSIONS[version]


def phase_dev(state: dict, version: int) -> None:
    need(state, "gate", "dev")
    if "frozen" in state:
        raise SystemExit("prompt already frozen; the dev half is closed")
    if version > MAX_REVISIONS:
        raise SystemExit(f"at most {MAX_REVISIONS} revisions")
    done = [r["version"] for r in state.get("dev", [])]
    if version in done:
        print(f"version {version} already run; metrics in the JSON")
        return
    if done and version != max(done) + 1 or not done and version != 0:
        raise SystemExit("versions run in order 0, 1, 2, 3")
    _, dev, _ = a631()
    system = system_for(version)
    stats = asyncio.run(
        vf.label(
            a631_jobs(dev),
            model=vf.HAIKU,
            cut=4000,
            system=system,
            cap_usd=VALIDATION_CAP_USD,
            spent_before=spend(state, "validation"),
            concurrency=16,
            run_tag=f"dev-v{version}",
        )  # fmt: skip
    )
    add_spend(state, "validation", f"dev-v{version}", stats)
    labels = vf.labels_frame(vf.HAIKU, 4000, vf.prompt_hash(system))
    metrics = v1_metrics(dev, labels)
    state.setdefault("dev", []).append(
        {"version": version, "prompt_hash": vf.prompt_hash(system), "model": vf.HAIKU,
         "cut": 4000, "metrics": metrics, "passes": passes(metrics), "cost": stats.as_dict()}
    )  # fmt: skip
    save_state(state)
    print(
        json.dumps(
            {"version": version, **metrics["all"], "invalid": metrics["invalid"]},
            indent=1,
        )
    )
    print(json.dumps(metrics["by_tier"], indent=1))
    print(f"validation spend so far ${spend(state, 'validation'):.3f}")


def phase_freeze(state: dict, version: int) -> None:
    dev = need(state, "dev", "freeze")
    if "frozen" in state:
        raise SystemExit("already frozen")
    if version not in [r["version"] for r in dev]:
        raise SystemExit("freeze a version that ran on the dev half")
    state["frozen"] = {
        "version": version,
        "prompt_hash": vf.prompt_hash(system_for(version)),
        "system_sha256": vf.hashlib.sha256(system_for(version).encode()).hexdigest(),
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    save_state(state)
    print(state["frozen"])


def phase_test(state: dict) -> None:
    fr = need(state, "frozen", "test")
    gate = need(state, "gate", "test")
    _, _, test = a631()
    system = system_for(fr["version"])
    results = []
    for c in gate["candidates"]:
        if c["status"] != "kept":
            results.append({**c, "tested": False})
            continue
        stats = asyncio.run(
            vf.label(
                a631_jobs(test),
                model=c["model"],
                cut=c["cut"],
                system=system,
                cap_usd=VALIDATION_CAP_USD,
                spent_before=spend(state, "validation"),
                concurrency=16,
                run_tag=f"test-{c['model']}-{c['cut']}",
            )  # fmt: skip
        )
        add_spend(state, "validation", f"test-{c['model']}-{c['cut']}", stats)
        labels = vf.labels_frame(c["model"], c["cut"], fr["prompt_hash"])
        m = v1_metrics(test, labels)
        ok = passes(m)
        results.append(
            {
                **c,
                "tested": True,
                "metrics": m,
                "passes": ok,
                "passes_all": all(ok.values()) and m["missing_labels"] == 0,
            }
        )
        print(c["model"], c["cut"], json.dumps(m["all"]), ok, flush=True)
    passing = sorted(
        [r for r in results if r.get("passes_all")], key=lambda r: r["projected_usd"]
    )
    state["v1_test"] = results
    state["choice"] = (
        {"model": passing[0]["model"], "cut": passing[0]["cut"], "projected_usd": passing[0]["projected_usd"],
         "rule": "cheapest projected cost among candidates passing the bar"}
        if passing else {"model": None, "cut": None, "rule": "no candidate passes the bar: no full run"}
    )  # fmt: skip
    save_state(state)
    print("choice:", state["choice"])
    print(f"validation spend so far ${spend(state, 'validation'):.3f}")


def corpus_jobs(cand: pd.DataFrame, days: list[vf.VotingDay]) -> list[vf.Job]:
    """Load head/subhead/body for the candidate ids, quarter by quarter."""
    by_day = {d.day.isoformat(): d for d in days}
    files = corpus_files(days)
    jobs: list[vf.Job] = []
    cand = cand.copy()
    for label, q in sorted(files.items()):
        qf, qt = q["date_from"], q["date_to"]
        sub = cand[(cand["local_date"] >= qf) & (cand["local_date"] <= qt)]
        if sub.empty:
            continue
        t = pq.read_table(PARQUET_DIR / f"{label}.parquet", columns=["id", "head", "subhead", "body"],
                          filters=[("id", "in", sub["id"].unique().tolist())])  # fmt: skip
        text = t.to_pandas().drop_duplicates("id").set_index("id")
        for r in sub.itertuples():
            row = text.loc[r.id]
            jobs.append(vf.Job(r.id, by_day[r.voting_day], r.language, row["head"] or "",
                               row["subhead"] or "", (row["body"] or "")[: max(vf.CUTS)]))  # fmt: skip
    return jobs


def phase_probe(state: dict) -> None:
    ch = need(state, "choice", "probe")
    if not ch["model"]:
        raise SystemExit("no model chosen: no full run")
    days, _ = days_and_keywords()
    cand = pd.read_parquet(CANDIDATES)
    sample = cand.sample(n=min(4000, len(cand)), random_state=SEED)
    jobs = corpus_jobs(sample, days)
    system = system_for(state["frozen"]["version"])
    stats = asyncio.run(
        vf.label(
            jobs,
            model=ch["model"],
            cut=ch["cut"],
            system=system,
            cap_usd=FULL_CAP_USD,
            spent_before=spend(state, "full"),
            concurrency=64,
            deadline=time.monotonic() + PROBE_SECONDS,
            run_tag="probe",
            progress_every=500,
        )  # fmt: skip
    )
    add_spend(state, "full", "probe", stats)
    rate = stats.calls / stats.seconds if stats.seconds else 0
    remaining = state["stage1"]["n_candidates"] - stats.calls
    state["probe"] = {
        "concurrency": 64, "seconds": stats.seconds, "calls": stats.calls,
        "calls_per_s": round(rate, 2), "rate_limited": stats.rate_limited,
        "usd": round(stats.usd, 4), "mean_usd_per_call": stats.usd / stats.calls if stats.calls else None,
        "expected_full_run_h": round(remaining / rate / 3600, 2) if rate else None,
        "expected_full_run_usd": round(remaining * stats.usd / stats.calls + stats.usd, 2) if stats.calls else None,
        "clock_left_h": round(clock_left_s() / 3600, 2),
    }  # fmt: skip
    save_state(state)
    print(json.dumps(state["probe"], indent=1))


def phase_full(state: dict) -> None:
    ch = need(state, "choice", "full")
    need(state, "probe", "full")
    days, _ = days_and_keywords()
    cand = pd.read_parquet(CANDIDATES)
    system = system_for(state["frozen"]["version"])
    t0 = time.monotonic()
    jobs = corpus_jobs(cand, days)
    print(f"{len(jobs):,} jobs loaded in {time.monotonic() - t0:.0f}s", flush=True)
    margin = 20 * 60  # leave time for V2 and the report
    stats = asyncio.run(
        vf.label(
            jobs,
            model=ch["model"],
            cut=ch["cut"],
            system=system,
            cap_usd=FULL_CAP_USD,
            spent_before=spend(state, "full"),
            concurrency=64,
            deadline=time.monotonic() + clock_left_s() - margin,
            run_tag="full",
            progress_every=5000,
        )  # fmt: skip
    )
    add_spend(state, "full", "full", stats)
    save_state(state)
    write_labels(state, cand)
    print(json.dumps(stats.as_dict(), indent=1))


def write_labels(state: dict, cand: pd.DataFrame) -> None:
    ch, fr = state["choice"], state["frozen"]
    lab = vf.labels_frame(ch["model"], ch["cut"], fr["prompt_hash"])
    out = cand.merge(
        lab[["id", "voting_day", "main", "category", "valid"]],
        on=["id", "voting_day"],
        how="left",
    )
    out["model"], out["cut"], out["prompt_hash"] = (
        ch["model"],
        ch["cut"],
        fr["prompt_hash"],
    )
    out = out[
        [
            "id",
            "voting_day",
            "medium_code",
            "pubtime",
            "language",
            "main",
            "category",
            "valid",
            "model",
            "cut",
            "prompt_hash",
        ]
    ]
    out.to_parquet(OUT_LABELS, index=False)
    labelled = out["main"].notna()
    pos = out[
        out["main"].notna() & ~out["main"].isin(["roundup", "none", "invalid"])
    ].copy()
    pos["month"] = (
        pd.to_datetime(pos["pubtime"], utc=True)
        .dt.tz_convert("Europe/Zurich")
        .dt.strftime("%Y-%m")
    )
    counts = pos.groupby(["main", "medium_code", "month"]).size()
    state["full_run"] = {
        "n_candidates": len(out),
        "n_labelled": int(labelled.sum()),
        "complete": bool(labelled.all()),
        "main_counts": out["main"]
        .map(
            lambda s: (
                s if s in ("roundup", "none", "invalid") or pd.isna(s) else "proposal"
            )
        )
        .fillna("unlabelled")
        .value_counts()
        .to_dict(),
        "category_counts": out["category"].fillna("null").value_counts().to_dict(),
        "invalid": int((out["main"] == "invalid").sum()),
        "positives_by_language": pos["language"].value_counts().to_dict(),
        "counts_vote_outlet_month": {
            f"{a}|{c}|{m}": int(n) for (a, c, m), n in counts.items()
        },
        "counts_vote": pos["main"].value_counts().to_dict(),
        "labels_sha256": sha256_file(OUT_LABELS),
    }
    save_state(state)


def phase_v2(state: dict) -> None:
    ch = need(state, "choice", "v2")
    if not state.get("full_run", {}).get("complete"):
        print("warning: full run incomplete; V2 samples among labelled candidates")
    days, _ = days_and_keywords()
    labels = pd.read_parquet(OUT_LABELS).merge(
        pd.read_parquet(CANDIDATES)[["id", "voting_day", "local_date"]],
        on=["id", "voting_day"],
    )
    pool = labels[
        (labels["voting_day"] != A631_DAY.isoformat()) & labels["main"].notna()
    ].copy()
    pool["year"] = pool["voting_day"].str[:4]
    pool["pos"] = ~pool["main"].isin(["roundup", "none", "invalid"])
    cells = {k: g for k, g in pool.groupby(["language", "year", "pos"])}
    rng = random.Random(SEED)
    keys = sorted(cells)
    quota = {k: V2_N // len(keys) for k in keys}
    for k in rng.sample(keys, V2_N - sum(quota.values())):
        quota[k] += 1
    # Short cells give their surplus to the others, by seed.
    while True:
        short = {k: quota[k] - len(cells[k]) for k in keys if quota[k] > len(cells[k])}
        if not short:
            break
        extra = 0
        for k, s in short.items():
            quota[k] -= s
            extra += s
        room = [k for k in keys if quota[k] < len(cells[k])]
        if not room:
            break
        for _ in range(extra):
            room = [k for k in keys if quota[k] < len(cells[k])]
            if not room:
                break
            quota[rng.choice(room)] += 1
    sample = pd.concat(
        [cells[k].sample(n=quota[k], random_state=SEED) for k in keys if quota[k]]
    )
    system = system_for(state["frozen"]["version"])
    jobs = corpus_jobs(sample, days)
    stats = asyncio.run(
        vf.label(
            jobs,
            model=vf.OPUS,
            cut=ch["cut"],
            system=system,
            cap_usd=VALIDATION_CAP_USD,
            spent_before=spend(state, "validation"),
            concurrency=16,
            run_tag="v2",
            progress_every=50,
        )  # fmt: skip
    )
    add_spend(state, "validation", "v2-opus", stats)
    ref = vf.labels_frame(vf.OPUS, ch["cut"], state["frozen"]["prompt_hash"])
    m = sample.merge(
        ref[["id", "voting_day", "main"]].rename(columns={"main": "ref"}),
        on=["id", "voting_day"],
        how="inner",
    )

    def agree(x: pd.DataFrame) -> dict[str, Any]:
        a_pos = ~x["main"].isin(["roundup", "none", "invalid"])
        b_pos = ~x["ref"].isin(["roundup", "none", "invalid"])
        both, only_a, only_b = (
            int((a_pos & b_pos).sum()),
            int((a_pos & ~b_pos).sum()),
            int((~a_pos & b_pos).sum()),
        )
        return {
            "n": len(x),
            "kappa_main": float(cohen_kappa_score(x["main"], x["ref"])) if x["main"].nunique() + x["ref"].nunique() > 2 else None,
            "kappa_binary": float(cohen_kappa_score(a_pos, b_pos)) if len(set(a_pos) | set(b_pos)) > 1 else None,
            "positive_agreement": 2 * both / (2 * both + only_a + only_b) if both + only_a + only_b else None,
            "exact_agreement": float((x["main"] == x["ref"]).mean()),
            "chosen_pos_ref_neg": only_a,
            "chosen_neg_ref_pos": only_b,
        }  # fmt: skip

    state["v2"] = {
        "reference_model": vf.OPUS,
        "n_planned": V2_N,
        "n_labelled": len(m),
        "cells": {f"{k[0]}|{k[1]}|{'pos' if k[2] else 'neg'}": quota[k] for k in keys},
        "overall": agree(m),
        "by_language": {lang: agree(g) for lang, g in m.groupby("language")},
        "flag": [
            lang
            for lang, g in m.groupby("language")
            if (agree(g)["kappa_main"] or 0) < 0.6
        ],
        "cost": stats.as_dict(),
    }
    save_state(state)
    print(
        json.dumps(
            {k: state["v2"][k] for k in ("overall", "by_language", "flag")}, indent=1
        )
    )
    print(f"validation spend so far ${spend(state, 'validation'):.3f}")


def phase_v3(state: dict, fog_csv: Path | None) -> None:
    """Spearman rho against fög article counts, if a usable table exists."""
    if fog_csv is None or not fog_csv.exists():
        state["v3"] = {"done": False, "reason": "no usable per-proposal article counts "
                       "from the fög Abstimmungsmonitor were found; see v3_search"}  # fmt: skip
        save_state(state)
        return
    fog = pd.read_csv(fog_csv, dtype={"anr": str})
    counts = state["full_run"]["counts_vote"]
    # fög reports AHV 21 and its VAT financing (659, 660) as one "AHV-Reform":
    # our two counts are summed for that row.
    fog["ours"] = fog["anr"].map(lambda a: sum(counts.get(x, 0) for x in a.split("+")))
    rho, p = spearmanr(fog["fog_articles"], fog["ours"])
    by_lang = {}
    state["v3"] = {
        "done": True,
        "source": str(fog_csv.relative_to(REPO_ROOT)),
        "n_rows": len(fog),
        "spearman_rho": float(rho),
        "p": float(p),
        "pairs": fog[["anr", "fog_articles", "ours"]].to_dict(orient="records"),
        "differences": "fög: final Abstimmungsmonitor reports (via Swissvotes), ~26 "
        "titles of its own sample (mostly news sites, SRF/RTS, a few print), 11 "
        "weeks ending one week before the vote, an article covering several "
        "proposals counted for each (roundups included). Ours: 15 outlets of "
        "docs/outlets.md, J-56..J+3, main subject only, roundups excluded. Only "
        "the rank order is compared.",
    }
    del by_lang
    save_state(state)
    print(state["v3"])


def phase_report(state: dict) -> None:
    state["totals"] = {
        "validation_usd": round(spend(state, "validation"), 4),
        "full_usd": round(spend(state, "full"), 4),
        "keywords_usd": json.loads((DATA_OUT / "vote_keywords.json").read_text())[
            "usd"
        ],
        "wall_clock_h": round(
            (datetime.now(UTC) - WALL_CLOCK_START).total_seconds() / 3600, 2
        ),
    }
    save_state(state)
    print(json.dumps(state["totals"], indent=1))


def main() -> int:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "phase",
        choices=[
            "stage1",
            "gate",
            "dev",
            "freeze",
            "test",
            "probe",
            "full",
            "v2",
            "v3",
            "report",
        ],
    )
    ap.add_argument("--version", type=int, default=0)
    ap.add_argument("--fog", type=Path, default=DATA_OUT / "vote_filter_fog.csv")
    ap.add_argument(
        "--exploratory",
        action="store_true",
        help="probe/full/v2/v3 with the closest candidate when none passes the "
        "bar; outputs labelled exploratory, outside the verdict",
    )
    a = ap.parse_args()
    state = load_state()
    ROOT.update(state)
    state = ROOT
    if a.exploratory:
        global OUT_LABELS
        if state.get("choice", {}).get("model"):
            raise SystemExit("a candidate passed the bar: no exploratory run needed")
        ex = state.setdefault("exploratory", {})
        for k in SHARED:
            if k in state:
                ex[k] = state[k]
        if "choice" not in ex:
            tested = [r for r in state["v1_test"] if r.get("tested")]

            def shortfall(r: dict) -> tuple[int, float]:
                m, ok = r["metrics"]["all"], r["passes"]
                gap = 0.0
                if not ok["precision"]:
                    gap += BAR["precision"] - m["precision"]
                if not ok["recall"]:
                    gap += BAR["recall"] - m["recall"]
                if not ok["count_error"]:
                    gap += abs(m["count_error"]) - BAR["count_error"]
                return (sum(not v for v in ok.values()), gap)

            best = min(tested, key=shortfall)
            ex["choice"] = {
                "model": best["model"],
                "cut": best["cut"],
                "projected_usd": best["projected_usd"],
                "rule": "EXPLORATORY, outside the verdict: no candidate passed the "
                "bar; closest = fewest failed criteria, then smallest total "
                "shortfall. Run at the user's request to obtain the filtered "
                "articles; its outputs carry no validated precision/recall.",
                "shortfall": shortfall(best),
            }
        state = ex
        OUT_LABELS = DATA_OUT / "vote_filter_labels_exploratory.parquet"
    state.setdefault("spec", "docs/vote_filter_spec.md")
    state.setdefault("seed", SEED)
    state.setdefault("config", {
        "window_days": [-vf.WINDOW_BEFORE_DAYS, vf.WINDOW_AFTER_DAYS], "cuts": list(vf.CUTS),
        "bar": BAR, "caps_usd": {"validation": VALIDATION_CAP_USD, "full": FULL_CAP_USD},
        "wall_clock_max_h": WALL_CLOCK_MAX_H, "wall_clock_start": WALL_CLOCK_START.isoformat(),
        "outlet_codes": OUTLET_CODES, "prices_per_mtok": vf.PRICES,
    })  # fmt: skip
    if clock_left_s() <= 0 and a.phase not in ("report", "v3"):
        raise SystemExit("6 h wall clock reached: hard stop")
    {
        "stage1": lambda: phase_stage1(state),
        "gate": lambda: phase_gate(state),
        "dev": lambda: phase_dev(state, a.version),
        "freeze": lambda: phase_freeze(state, a.version),
        "test": lambda: phase_test(state),
        "probe": lambda: phase_probe(state),
        "full": lambda: phase_full(state),
        "v2": lambda: phase_v2(state),
        "v3": lambda: phase_v3(state, a.fog),
        "report": lambda: phase_report(state),
    }[a.phase]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
