"""Article stance on the 2021 votes, three LLMs, one call per (article, vote, model).

    .venv/bin/python -u scripts/29_article_stance.py PHASE

Spec: docs/vote_stance_spec.md. Codebook: docs/vote_stance_codebook.md, Part B.

Phases, in order (spec § 9):
- inputs: fetch the staged inputs from the private bucket `vote-stance`
  (sha256 and row counts checked against the manifest), and the raw calls
  already synced there.
- fixtures (P4): the 10 invented cases of tests/fixtures/vote_stance_cases.json,
  each model against the expected label; bar ≥ 8 of 10.
- pilot (P5): 60 pairs (30 de, 30 fr, stratified by outlet and vote, seed 0)
  × 3 models. Gate per model: invalid ≤ 10 %, evidence failures ≤ 10 %. Sets
  the concurrency from the 429 rate.
- run (P6): every pair, replicate 0.
- replicates (P7): 150 pairs (stratified by language and vote, seed 0),
  replicate 1.
- store (P8): Supabase `article_stance_calls` (no evidence, no reason), read
  back, and the `article_stance` view against the Python aggregation.
- sync: copy the raw calls to the bucket now.

This file also holds the runtime shared with 28_vote_axes.py and
30_vote_stance_indices.py: the state, the bucket sync, the models, the run loop
and the parsing of the raw calls.

Raw calls (with evidence and reasons, so with article text) live only in
data/interim/vote_stance/calls_<model>.jsonl and in the private bucket, under
2021/calls/. They are pulled from the bucket before anything else, so a
restarted sandbox resumes instead of calling again, and pushed every 10
minutes and at the end of each phase. Logs hold counts, ETA and errors, never
text.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from mediapos import entity_run as er
from mediapos import vote_stance as vs
from mediapos.config import DATA_INTERIM, REPO_ROOT

WORK = DATA_INTERIM / "vote_stance"
LOGS = WORK / "logs"
INPUTS = WORK / "inputs"
STATE = WORK / "state.json"
CALLS = WORK / "stance_calls.parquet"  # parsed calls, no evidence, no reason, no text
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "vote_stance_cases.json"
MIGRATION = "supabase/migrations/20261210120000_vote_stance.sql"

BUCKET = "vote-stance"
INPUT_PREFIX = "2021/inputs"
INPUT_FILES = ("articles.parquet", "votes.parquet", "checks.parquet")
CALLS_PREFIX = "2021/calls"
STATE_OBJECT = "2021/state/state.json"
SYNC_EVERY = 600.0  # seconds

SEED = 0
PILOT_PER_LANGUAGE = 30
N_REPLICATES = 150
PAGE = 1_000

# Bars set in the spec before the run (§ 6, § 9). Never changed after a result.
FIXTURE_MIN = 8
INVALID_MAX = 0.10
QUOTE_FAIL_MAX = 0.10


# ------------------------------------------------------------------ state ----


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(
        json.dumps(er.nan_to_none(state), indent=2, ensure_ascii=False) + "\n"
    )


def git_commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=REPO_ROOT
    ).stdout.strip()


def slot_config(state: dict, slot: str) -> dict:
    """Model id, structured-output flag and concurrency of one slot."""
    model_id = vs.MODELS.get(slot) or vs.STANDIN[slot]
    cfg = state.get("slots", {}).get(slot, {})
    return {
        "model_id": model_id,
        "structured": cfg.get("structured", True),
        "concurrency": cfg.get("concurrency", vs.CONCURRENCY_START),
    }


def active_slots(state: dict) -> list[str]:
    """The three slots counted in the majority, after any stand-in swap."""
    out = []
    for slot in vs.MODELS:
        out.append(state.get("standin", {}).get(slot, slot))
    return out


def all_slots(state: dict) -> list[str]:
    """Every slot that made calls: the active ones and any replaced one."""
    return list(vs.MODELS) + [s for s in state.get("standin", {}).values()]


# ------------------------------------------------------------ bucket sync ----


def storage():
    from mediapos.remote_inputs import client

    return client().storage.from_(BUCKET)


def cache_files() -> list[Path]:
    return sorted(WORK.glob("calls_*.jsonl"))


def pull_sync() -> dict:
    """Merge the bucket's raw calls into the local cache files, by key.

    A key present on both sides holds the same request; the local row is kept.
    The state file is fetched only when there is none locally.
    """
    WORK.mkdir(parents=True, exist_ok=True)
    st = storage()
    report = {}
    for obj in st.list(CALLS_PREFIX):
        name = obj["name"]
        if not name.endswith(".jsonl"):
            continue
        remote = st.download(f"{CALLS_PREFIX}/{name}").decode("utf-8")
        tmp = WORK / f".remote_{name}"
        tmp.write_text(remote)
        remote_rows, _ = er.read_cache(tmp)
        tmp.unlink()
        path = WORK / name
        local_rows, _ = er.read_cache(path)
        keys = {r["key"] for r in local_rows}
        added = [r for r in remote_rows if r["key"] not in keys]
        if added or not path.exists():
            rows = local_rows + added
            path.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
            )
        report[name] = {
            "local": len(local_rows),
            "remote": len(remote_rows),
            "added": len(added),
        }
    if not STATE.exists():
        try:
            STATE.write_bytes(st.download(STATE_OBJECT))
            report["state"] = "fetched"
        except Exception as e:  # noqa: BLE001 — storage raises its own error types
            report["state"] = f"none in bucket ({type(e).__name__})"
    print(f"[sync] pulled: {json.dumps(report)}", flush=True)
    return report


def push_sync() -> dict:
    """Upload every local cache file and the state to the bucket (upsert)."""
    st = storage()
    opts = {"upsert": "true", "content-type": "application/octet-stream"}
    report = {}
    for path in cache_files():
        data = path.read_bytes()
        st.upload(f"{CALLS_PREFIX}/{path.name}", data, file_options=opts)
        report[path.name] = data.count(b"\n")
    if STATE.exists():
        st.upload(STATE_OBJECT, STATE.read_bytes(), file_options=opts)
    print(f"[sync] pushed {json.dumps(report)} at {now()}", flush=True)
    return report


# ----------------------------------------------------------------- inputs ----


def load_inputs() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    articles = pd.read_parquet(INPUTS / "articles.parquet")
    votes = pd.read_parquet(INPUTS / "votes.parquet")
    checks = pd.read_parquet(INPUTS / "checks.parquet")
    for f in (articles, votes, checks):
        f["vote_id"] = f["vote_id"].astype(str)
    return articles, votes, checks


def proposal_titles(votes: pd.DataFrame) -> dict[tuple[str, str], str]:
    out = {}
    for v in votes.itertuples():
        out[(v.vote_id, "de")] = v.title_de
        out[(v.vote_id, "fr")] = v.title_fr
    return out


# ----------------------------------------------------------------- models ----


@dataclass
class Job:
    key: str
    system: str
    user: str
    schema: dict
    max_tokens: int


# The API allows 15 requests a minute per key, all models together (measured
# 2026-12-10: x-ratelimit-limit 15). One pacer per process, under that limit.
RPM = 14.0
_LIMITER: er.RateLimiter | None = None


def limiter() -> er.RateLimiter:
    global _LIMITER
    if _LIMITER is None:
        _LIMITER = er.RateLimiter(RPM)
    return _LIMITER


def make_model(state: dict, slot: str) -> er.Model:
    cfg = slot_config(state, slot)
    ep = er.Endpoint(
        vs.API_URL, vs.API_KEY_ENV, structured=cfg["structured"], limiter=limiter()
    )
    return er.Model(
        cfg["model_id"],
        er.Budget(float("inf"), 0.0),
        work=WORK,
        concurrency=cfg["concurrency"],
        temperature=0,
        endpoint=ep,
    )


def cache_rows(state: dict, slot: str) -> dict[str, dict]:
    """The raw calls of one slot, by key, read from its cache file."""
    rows, _ = er.read_cache(er.cache_path(slot_config(state, slot)["model_id"], WORK))
    return {r["key"]: r for r in rows}


class Tracker:
    """Per-model counts, ETA and tokens to the log every 30 s; never text."""

    def __init__(self, label: str, totals: dict[str, int], every: float = 30.0):
        self.label, self.totals, self.every = label, totals, every
        self.done = dict.fromkeys(totals, 0)
        self.new = dict.fromkeys(totals, 0)
        self.failed = dict.fromkeys(totals, 0)
        self.t0 = time.monotonic()
        self.last = 0.0

    def tick(self, slot: str, new: bool, failed: bool = False) -> None:
        self.done[slot] += 1
        self.new[slot] += new
        self.failed[slot] += failed
        self.report()

    def report(self, force: bool = False) -> None:
        t = time.monotonic()
        if not force and t - self.last < self.every:
            return
        self.last = t
        el = t - self.t0
        done, total = sum(self.done.values()), sum(self.totals.values())
        # The slowest model sets the ETA.
        etas = []
        for s in self.totals:
            rest = self.totals[s] - self.done[s]
            rate = self.new[s] / el if el > 0 and self.new[s] else 0.0
            etas.append(
                rest / rate / 60 if rate else (0.0 if rest == 0 else float("nan"))
            )
        eta = max(etas) if not any(np.isnan(etas)) else float("nan")
        per = " ".join(
            f"{s}={self.done[s]}/{self.totals[s]}(new {self.new[s]}, fail "
            f"{self.failed[s]})"
            for s in self.totals
        )
        print(
            f"[{self.label}] {done}/{total} ({done / max(total, 1):.1%}) {per} | "
            f"{el / 60:.1f} min, eta {eta:.1f} min",
            flush=True,
        )
        LOGS.mkdir(parents=True, exist_ok=True)
        (LOGS / f"{self.label}.progress.json").write_text(
            json.dumps(
                {
                    "at": now(),
                    "done": self.done,
                    "totals": self.totals,
                    "new": self.new,
                    "failed": self.failed,
                    "elapsed_min": el / 60,
                    "eta_min": None if np.isnan(eta) else eta,
                }
            )
        )


async def run_jobs(state: dict, jobs: dict[str, list[Job]], label: str) -> dict:
    """Send every job of every slot; a key already cached costs nothing.

    A call that still fails after the client's retries is counted, not written,
    and left for a rerun. The raw calls are pushed to the bucket every 10
    minutes and at the end.
    """
    models = {slot: make_model(state, slot) for slot in jobs}
    for slot, m in models.items():
        if m.truncated:
            print(
                f"[{label}] {slot}: dropped {m.truncated} truncated last line",
                flush=True,
            )
    tracker = Tracker(label, {s: len(j) for s, j in jobs.items()})
    failures: Counter = Counter()
    print(
        f"[{label}] "
        + ", ".join(
            f"{s}: {len(j)} jobs, concurrency "
            f"{slot_config(state, s)['concurrency']}, structured "
            f"{slot_config(state, s)['structured']}"
            for s, j in jobs.items()
        ),
        flush=True,
    )

    async def worker(slot: str, model: er.Model, queue: asyncio.Queue) -> None:
        while True:
            try:
                job = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            if job.key in model.rows and not model.cut_short(
                model.rows[job.key], job.max_tokens
            ):
                tracker.tick(slot, new=False)
                continue
            try:
                await model.ask(
                    job.system,
                    job.user,
                    schema=job.schema,
                    max_tokens=job.max_tokens,
                    key=job.key,
                )
            except RuntimeError as e:
                failures[(slot, str(e)[:80])] += 1
                tracker.tick(slot, new=False, failed=True)
                continue
            tracker.tick(slot, new=True)

    async def syncer() -> None:
        while True:
            await asyncio.sleep(SYNC_EVERY)
            try:
                await asyncio.to_thread(push_sync)
            except Exception as e:  # noqa: BLE001 — a failed sync must not stop the run
                print(f"[sync] push failed: {type(e).__name__}", flush=True)

    sync_task = asyncio.create_task(syncer())
    try:
        async with asyncio.TaskGroup() as tg:
            for slot, model in models.items():
                queue: asyncio.Queue = asyncio.Queue()
                for job in jobs[slot]:
                    queue.put_nowait(job)
                for _ in range(slot_config(state, slot)["concurrency"]):
                    tg.create_task(worker(slot, model, queue))
    finally:
        sync_task.cancel()
        tracker.report(force=True)
        for m in models.values():
            await m.close()
        push_sync()
    out = {
        "at": now(),
        "jobs": {s: len(j) for s, j in jobs.items()},
        "new_calls": tracker.new,
        "failed": {f"{s}: {e}": n for (s, e), n in failures.items()},
        "retries_by_status": {s: dict(m.retry_status) for s, m in models.items()},
        "minutes": round((time.monotonic() - tracker.t0) / 60, 2),
    }
    print(json.dumps(out), flush=True)
    return out


# ---------------------------------------------------------------- parsing ----


def stance_job(
    state: dict, slot: str, article: dict, title: str, replicate: int
) -> Job:
    model_id = slot_config(state, slot)["model_id"]
    return Job(
        key=vs.stance_key(
            article["article_id"], article["vote_id"], model_id, replicate
        ),
        system=vs.CODEBOOK["stance_system"],
        user=vs.stance_prompt(article, title),
        schema=vs.STANCE_SCHEMA,
        max_tokens=state.get("max_tokens_stance", vs.MAX_TOKENS_STANCE),
    )


def parse_stance(
    state: dict,
    articles: pd.DataFrame,
    slots: list[str],
    replicates: tuple[int, ...] = (0, 1),
) -> pd.DataFrame:
    """One row per answered call: label, quote_ok, error, tokens. No text.

    A call never answered (failed after retries) has no row.
    """
    rows = []
    for slot in slots:
        cache = cache_rows(state, slot)
        model_id = slot_config(state, slot)["model_id"]
        for a in articles.to_dict("records"):
            text = vs.sent_text(a)
            for rep in replicates:
                key = vs.stance_key(a["article_id"], a["vote_id"], model_id, rep)
                r = cache.get(key)
                if r is None:
                    continue
                p = vs.validate_stance(r["text"], text, finished=r["finished"])
                rows.append(
                    {
                        "key": key,
                        "article_id": a["article_id"],
                        "vote_id": a["vote_id"],
                        "model": slot,
                        "model_id": model_id,
                        "served_model": r.get("served_model"),
                        "replicate": rep,
                        "codebook_sha": vs.STANCE_CODEBOOK_SHA,
                        "prompt_sha": vs.STANCE_PROMPT_SHA,
                        "label": p.label,
                        "quote_ok": p.quote_ok,
                        "error": p.error,
                        "input_tokens": r.get("input_tokens"),
                        "output_tokens": r.get("output_tokens"),
                        "reasoning_tokens": r.get("reasoning_tokens"),
                        "latency_s": r.get("latency_s"),
                        "structured": r.get("structured"),
                        "finish_reason": r.get("finish_reason"),
                    }
                )
    cols = [
        "key",
        "article_id",
        "vote_id",
        "model",
        "model_id",
        "served_model",
        "replicate",
        "codebook_sha",
        "prompt_sha",
        "label",
        "quote_ok",
        "error",
        "input_tokens",
        "output_tokens",
        "reasoning_tokens",
        "latency_s",
        "structured",
        "finish_reason",
    ]
    return pd.DataFrame(rows, columns=cols)


def health(calls: pd.DataFrame, expected: dict[str, int] | None = None) -> dict:
    """Per model: answered, missing, invalid rate, evidence-failure rate, labels."""
    out = {}
    for slot, c in calls.groupby("model"):
        valid = c[c["error"].isna()]
        with_quote = valid[valid["label"] != "no_argument"]
        out[slot] = {
            "answered": len(c),
            "missing": (expected or {}).get(slot, len(c)) - len(c),
            "invalid": int(c["error"].notna().sum()),
            "invalid_rate": float(c["error"].notna().mean()) if len(c) else None,
            "errors": dict(Counter(e.split(":")[0] for e in c["error"].dropna())),
            "quote_fail": int((with_quote["quote_ok"] == False).sum()),  # noqa: E712
            "quote_fail_rate": float((with_quote["quote_ok"] == False).mean())  # noqa: E712
            if len(with_quote)
            else None,
            "labels": {k: int(v) for k, v in valid["label"].value_counts().items()},
            "finish_reasons": {
                str(k): int(v)
                for k, v in c["finish_reason"].value_counts(dropna=False).items()
            },
            "tokens_mean": {
                t: float(c[t].mean())
                for t in ("input_tokens", "output_tokens", "reasoning_tokens")
            },
            "tokens_total": {
                t: int(c[t].sum())
                for t in ("input_tokens", "output_tokens", "reasoning_tokens")
            },
            "latency_s_median": float(c["latency_s"].median()) if len(c) else None,
            "served_models": sorted({str(x) for x in c["served_model"].dropna()}),
        }
    return out


def pair_table(
    calls: pd.DataFrame, slots: list[str], replicate: int = 0
) -> pd.DataFrame:
    """One row per (article, vote) with a call: three labels, kept label, value,
    status (§ 4.2). Invalid calls count as no label.

    Built from the pairs that exist: a pivot over two index levels with
    dropna=False would cross every article with every vote.
    """
    c = calls[calls["replicate"] == replicate]
    labels: dict[tuple[str, str], dict[str, str | None]] = {}
    for aid, vid, model, label in zip(
        c["article_id"], c["vote_id"], c["model"], c["label"], strict=True
    ):
        labels.setdefault((aid, vid), {})[model] = None if pd.isna(label) else label
    out = []
    for (aid, vid), by_model in sorted(labels.items()):
        row = [by_model.get(s) for s in slots]
        kept, status = vs.majority_label(row)
        out.append(
            {
                "article_id": aid,
                "vote_id": vid,
                **{f"label_{s}": lab for s, lab in zip(slots, row, strict=True)},
                "n_valid": sum(x is not None for x in row),
                "label": kept,
                "value": vs.label_value(kept),
                "status": status,
            }
        )
    return pd.DataFrame(out)


# ----------------------------------------------------------------- phases ----


def phase_inputs(state: dict) -> None:
    from mediapos.remote_inputs import fetch_inputs

    manifest = fetch_inputs(BUCKET, INPUT_PREFIX, INPUT_FILES, INPUTS)
    articles, votes, checks = load_inputs()
    assert len(articles) == 3_024 and len(votes) == 13 and len(checks) == 13
    assert articles.groupby("language").size().to_dict() == {"de": 2_074, "fr": 950}
    assert articles["outlet"].nunique() == 15
    assert not articles.duplicated(["article_id", "vote_id"]).any()
    state["inputs"] = {
        "at": now(),
        "manifest_created_at": manifest["created_at"],
        "manifest_git_commit": manifest["git_commit"],
        "files": {
            k: {"sha256": v["sha256"], "rows": v["rows"]}
            for k, v in manifest["files"].items()
        },
        "duplicated_ids": manifest["input"]["duplicated_ids"],
        "duplicated_ids_with_differing_text": manifest["input"][
            "duplicated_ids_with_differing_text"
        ],
    }
    print(json.dumps(state["inputs"], indent=1), flush=True)


async def phase_fixtures(state: dict) -> None:
    cases = json.loads(FIXTURES.read_text())["cases"]
    slots = active_slots(state)
    jobs = {}
    for slot in slots:
        model_id = slot_config(state, slot)["model_id"]
        jobs[slot] = [
            Job(
                vs.call_key(
                    [c["id"], "fixture"],
                    model_id,
                    0,
                    vs.STANCE_CODEBOOK_SHA,
                    vs.STANCE_PROMPT_SHA,
                ),
                vs.CODEBOOK["stance_system"],
                vs.stance_prompt(c, c["proposal_title"]),
                vs.STANCE_SCHEMA,
                state.get("max_tokens_stance", vs.MAX_TOKENS_STANCE),
            )
            for c in cases
        ]
    run = await run_jobs(state, jobs, "fixtures")
    result = {}
    for slot in slots:
        cache = cache_rows(state, slot)
        per = {}
        for c, job in zip(cases, jobs[slot], strict=True):
            r = cache.get(job.key)
            if r is None:
                per[c["id"]] = {
                    "expected": c["expected"],
                    "got": None,
                    "error": "no answer",
                }
                continue
            p = vs.validate_stance(r["text"], vs.sent_text(c), finished=r["finished"])
            per[c["id"]] = {
                "expected": c["expected"],
                "got": p.label,
                "error": p.error,
                "quote_ok": p.quote_ok,
            }
        right = sum(v["got"] == v["expected"] for v in per.values())
        result[slot] = {
            "right": right,
            "of": len(cases),
            "passes": right >= FIXTURE_MIN,
            "cases": per,
        }
        print(
            f"[fixtures] {slot}: {right}/{len(cases)} right "
            f"({'pass' if right >= FIXTURE_MIN else 'FAIL'})",
            flush=True,
        )
    state["fixtures"] = {"at": now(), "bar": FIXTURE_MIN, "run": run, "models": result}


def pilot_sample(articles: pd.DataFrame) -> pd.DataFrame:
    parts = [
        vs.systematic_sample(
            articles[articles["language"] == lang],
            ["outlet", "vote_id"],
            PILOT_PER_LANGUAGE,
            seed=SEED,
        )
        for lang in ("de", "fr")
    ]
    return pd.concat(parts, ignore_index=True)


def replicate_sample(articles: pd.DataFrame) -> pd.DataFrame:
    return vs.systematic_sample(
        articles, ["language", "vote_id"], N_REPLICATES, seed=SEED
    )


def plan_order(frame: pd.DataFrame) -> pd.DataFrame:
    """Vote, then outlet, then article: the order the calls are sent in."""
    return frame.sort_values(["vote_id", "outlet", "article_id"], kind="stable")


def stance_jobs(
    state: dict,
    frame: pd.DataFrame,
    votes: pd.DataFrame,
    replicate: int,
    slots: list[str],
) -> dict[str, list[Job]]:
    titles = proposal_titles(votes)
    recs = plan_order(frame).to_dict("records")
    return {
        s: [
            stance_job(state, s, a, titles[(a["vote_id"], a["language"])], replicate)
            for a in recs
        ]
        for s in slots
    }


def concurrency_from_429(rate: float) -> int:
    """Pilot rule: no 429 -> 16 (the maximum); up to 2 % of calls -> 8; else 4."""
    if rate == 0:
        return vs.CONCURRENCY_MAX
    if rate <= 0.02:
        return 8
    return vs.CONCURRENCY_START


async def phase_pilot(state: dict) -> None:
    articles, votes, _ = load_inputs()
    sample = pilot_sample(articles)
    slots = active_slots(state)
    run = await run_jobs(state, stance_jobs(state, sample, votes, 0, slots), "pilot")
    calls = parse_stance(state, sample, slots, replicates=(0,))
    h = health(calls, dict.fromkeys(slots, len(sample)))
    gate = {}
    for slot in slots:
        hs = h.get(slot, {})
        inv, qf = hs.get("invalid_rate"), hs.get("quote_fail_rate")
        missing = hs.get("missing", len(sample))
        gate[slot] = {
            "invalid_rate": inv,
            "quote_fail_rate": qf,
            "missing": missing,
            "passes": inv is not None
            and inv <= INVALID_MAX
            and qf is not None
            and qf <= QUOTE_FAIL_MAX
            and missing == 0,
        }
        n429 = run["retries_by_status"].get(slot, {}).get("429", 0)
        rate = n429 / max(1, run["new_calls"].get(slot, 0))
        conc = concurrency_from_429(rate)
        if run["new_calls"].get(slot, 0) >= 30:  # a rerun with a few calls keeps it
            state.setdefault("slots", {}).setdefault(slot, {})["concurrency"] = conc
        conc = slot_config(state, slot)["concurrency"]
        gate[slot]["rate_429"] = rate
        gate[slot]["concurrency_set"] = conc
        print(
            f"[pilot] {slot}: invalid {inv}, quote failures {qf}, missing {missing}, "
            f"429 rate {rate:.3f} -> concurrency {conc}",
            flush=True,
        )
    sample_desc = {
        "n": len(sample),
        "by_language": sample.groupby("language").size().to_dict(),
        "outlets": int(sample["outlet"].nunique()),
        "votes": int(sample["vote_id"].nunique()),
    }
    agree = pair_table(calls, slots)
    state["pilot"] = {
        "at": now(),
        "sample": sample_desc,
        "run": run,
        "health": h,
        "gate": gate,
        "status": agree["status"].value_counts().to_dict(),
        "bars": {"invalid_max": INVALID_MAX, "quote_fail_max": QUOTE_FAIL_MAX},
    }


async def phase_run(state: dict) -> None:
    articles, votes, _ = load_inputs()
    slots = active_slots(state)
    run = await run_jobs(state, stance_jobs(state, articles, votes, 0, slots), "run")
    calls = parse_stance(state, articles, slots, replicates=(0,))
    h = health(calls, dict.fromkeys(slots, len(articles)))
    state["run"] = {"at": now(), "run": run, "health": h}
    for slot, hs in h.items():
        print(
            f"[run] {slot}: answered {hs['answered']}, missing {hs['missing']}, "
            f"invalid {hs['invalid']}, quote failures {hs['quote_fail']}",
            flush=True,
        )


async def phase_replicates(state: dict) -> None:
    articles, votes, _ = load_inputs()
    sample = replicate_sample(articles)
    slots = active_slots(state)
    run = await run_jobs(
        state, stance_jobs(state, sample, votes, 1, slots), "replicates"
    )
    state["replicates"] = {
        "at": now(),
        "run": run,
        "n": len(sample),
        "by_language": sample.groupby("language").size().to_dict(),
        "votes": int(sample["vote_id"].nunique()),
        "pairs": sorted(
            f"{a}|{v}"
            for a, v in zip(sample["article_id"], sample["vote_id"], strict=True)
        ),
    }


def clean(v: object) -> object:
    if hasattr(v, "item") and not isinstance(v, str):
        v = v.item()
    if isinstance(v, float) and np.isnan(v):
        return None
    if v is pd.NA or v is None:
        return None
    return v


def norm(rows: list[dict], keys: list[str], cols: list[str]) -> dict:
    def r6(x):
        x = clean(x)
        return round(float(x), 6) if isinstance(x, float) else x

    return {
        tuple(clean(r[k]) for k in keys): tuple(r6(r.get(c)) for c in cols)
        for r in rows
    }


def read_all(sb, table: str, cols: str) -> list[dict]:
    out, k = [], 0
    while True:
        page = (
            sb.table(table)
            .select(cols)
            .order("key" if "key" in cols.split(",") else "article_id")
            .range(k, k + PAGE - 1)
            .execute()
        )
        out.extend(page.data)
        if len(page.data) < PAGE:
            return out
        k += PAGE


def read_view(sb) -> list[dict]:
    out, k = [], 0
    while True:
        page = (
            sb.table("article_stance")
            .select("article_id,vote_id,labels,n_valid,label,value,status")
            .order("article_id")
            .order("vote_id")
            .range(k, k + PAGE - 1)
            .execute()
        )
        out.extend(page.data)
        if len(page.data) < PAGE:
            return out
        k += PAGE


STORE_COLS = [
    "key",
    "article_id",
    "vote_id",
    "model",
    "served_model",
    "replicate",
    "codebook_sha",
    "prompt_sha",
    "label",
    "quote_ok",
    "error",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "latency_s",
]


def upsert_models(sb, state: dict) -> list[dict]:
    replaced = state.get("standin", {})
    rows = []
    for slot in all_slots(state):
        active = slot in active_slots(state)
        note = None
        if slot in replaced:
            why = state.get("standin_reason", {}).get(slot, "")
            note = f"replaced by {replaced[slot]}: {why}"
        elif slot in replaced.values():
            note = "stand-in for " + next(k for k, v in replaced.items() if v == slot)
        rows.append(
            {
                "slot": slot,
                "model_id": slot_config(state, slot)["model_id"],
                "active": active,
                "note": note,
            }
        )
    sb.table("vote_stance_models").upsert(rows).execute()
    back = sb.table("vote_stance_models").select("*").execute().data
    return back


def phase_store(state: dict) -> None:
    from mediapos.remote_inputs import client

    articles, _, _ = load_inputs()
    slots = all_slots(state)
    calls = parse_stance(state, articles, slots)
    CALLS.parent.mkdir(parents=True, exist_ok=True)
    calls.to_parquet(CALLS, index=False)
    sb = client()
    models_back = upsert_models(sb, state)
    payload = [
        {c: clean(v) for c, v in zip(STORE_COLS, row, strict=True)}
        for row in calls[STORE_COLS].itertuples(index=False)
    ]
    for p in payload:
        for c in ("replicate", "input_tokens", "output_tokens", "reasoning_tokens"):
            if p[c] is not None:
                p[c] = int(p[c])
    for k in range(0, len(payload), PAGE):
        sb.table("article_stance_calls").upsert(payload[k : k + PAGE]).execute()
        print(
            f"[store] upserted {min(k + PAGE, len(payload)):,}/{len(payload):,}",
            flush=True,
        )
    remote = read_all(sb, "article_stance_calls", ",".join(STORE_COLS))
    local_n, back_n = (
        norm(payload, ["key"], STORE_COLS),
        norm(remote, ["key"], STORE_COLS),
    )
    calls_rb = {
        "local": len(local_n),
        "remote": len(back_n),
        "identical": local_n == back_n,
        "missing_remote": len(set(local_n) - set(back_n)),
        "extra_remote": len(set(back_n) - set(local_n)),
        "differing": sum(local_n[k] != back_n[k] for k in set(local_n) & set(back_n)),
    }

    active = active_slots(state)
    pairs = pair_table(calls, active)
    view = read_view(sb)
    # The view holds only pairs with at least one valid call of an active model.
    lp = {}
    for r in pairs[pairs["n_valid"] > 0].to_dict("records"):
        # clean(): pandas holds a missing label as NaN, the view as null.
        labels = {
            s: r[f"label_{s}"] for s in active if clean(r[f"label_{s}"]) is not None
        }
        lp[(r["article_id"], r["vote_id"])] = (
            labels,
            int(r["n_valid"]),
            clean(r["label"]),
            clean(r["value"]),
            r["status"],
        )
    vp = {
        (r["article_id"], r["vote_id"]): (
            r["labels"],
            r["n_valid"],
            r["label"],
            r["value"],
            r["status"],
        )
        for r in view
    }
    diff = Counter()
    names = ["labels", "n_valid", "label", "value", "status"]
    for k in set(lp) & set(vp):
        for n, a, b in zip(names, lp[k], vp[k], strict=True):
            if a != b:
                diff[n] += 1
    view_rb = {
        "python": len(lp),
        "view": len(vp),
        "missing_view": len(set(lp) - set(vp)),
        "extra_view": len(set(vp) - set(lp)),
        "differing_by_column": dict(diff),
        "identical": not diff and set(lp) == set(vp),
        "pairs_without_valid_call": int((pairs["n_valid"] == 0).sum())
        + (len(articles) - len(pairs)),
    }
    state["store_stance"] = {
        "at": now(),
        "migration": MIGRATION,
        "models": models_back,
        "calls": calls_rb,
        "view": view_rb,
    }
    print(json.dumps(state["store_stance"], indent=1, default=str), flush=True)
    if not (calls_rb["identical"] and view_rb["identical"]):
        save_state(state)
        raise SystemExit("Supabase rows or the view differ from the local tables")


def phase_sync(state: dict) -> None:
    pull_sync()
    push_sync()


PHASES: dict[str, Callable] = {
    "inputs": phase_inputs,
    "fixtures": phase_fixtures,
    "pilot": phase_pilot,
    "run": phase_run,
    "replicates": phase_replicates,
    "store": phase_store,
    "sync": phase_sync,
}


def run_phase(phases: dict[str, Callable], name: str, script: str) -> int:
    """Pull the raw calls, run one phase, save the state, push the calls."""
    WORK.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    if name != "sync":
        pull_sync()
    state = load_state()
    t0 = time.monotonic()
    fn = phases[name]
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(fn(state))
        else:
            fn(state)
    finally:
        rt = state.setdefault("runtime_s", {})
        rt[f"{script}:{name}"] = rt.get(f"{script}:{name}", 0) + round(
            time.monotonic() - t0
        )
        state["git_commit_last"] = git_commit()
        save_state(state)
        if name != "sync":
            push_sync()
    print(f"phase {name} done in {time.monotonic() - t0:.0f} s", flush=True)
    return 0


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 1 or args[0] not in PHASES:
        print(f"usage: 29_article_stance.py {{{'|'.join(PHASES)}}}")
        return 2
    return run_phase(PHASES, args[0], "29")


if __name__ == "__main__":
    raise SystemExit(main())
