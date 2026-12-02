"""Score how each article depicts each entity, with three LLMs (spec § 3).

    .venv/bin/python scripts/08_score_tone_llm.py --dry-run
    .venv/bin/python scripts/08_score_tone_llm.py --pair ARTICLE_ID ENTITY
    .venv/bin/python scripts/08_score_tone_llm.py --pilot 30
    .venv/bin/python scripts/08_score_tone_llm.py --all
    .venv/bin/python scripts/08_score_tone_llm.py --replicates 50
    .venv/bin/python scripts/08_score_tone_llm.py --all --retry-errors --concurrency 2

Inputs come from `mediapos.remote_inputs.fetch_tone_inputs` (checked hashes and
spans). Every call is written to `tone_calls`, valid or not; rerunning the same
command schedules only the keys that are missing, so a crash costs nothing.
`--retry-errors` also reschedules rows that failed at the API level (rate
limits, timeouts, 5xx); a model's invalid *answer* is never re-rolled.

`--dry-run` builds every prompt, checks the masking and prints three full
prompts (unmasked person, masked person, masked organisation). It calls
nothing. Its output holds article text: read it, never commit it.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import subprocess
import sys
import time
import uuid
from collections import Counter
from datetime import UTC, datetime

import openai
import pandas as pd
from dotenv import load_dotenv

from mediapos.config import DATA_INTERIM, REPO_ROOT, SEED
from mediapos.remote_inputs import fetch_tone_inputs
from mediapos.tone_llm import (
    CONDITIONS,
    MASKS,
    MAX_TOKENS,
    MODELS,
    PROMPT_SHA,
    RESPONSE_FORMAT,
    STANDIN,
    Pair,
    article_of_prompt,
    build_pairs,
    build_user_prompt,
    call_key,
    codebook_text,
    merge_spans,
    sha256,
    validate,
)

INPUTS = DATA_INTERIM / "remote_inputs"
OPENROUTER = "https://openrouter.ai/api/v1"
ATTEMPTS = 3
TIMEOUT = 120.0
# OpenRouter's documented switch; `--reasoning effort-none` is the fallback form.
REASONING = {"enabled": {"enabled": False}, "effort-none": {"effort": "none"}}
PROVIDER = {"data_collection": "deny", "require_parameters": True}


def git_commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=REPO_ROOT, capture_output=True, text=True
    ).stdout.strip()


# --------------------------------------------------------------- selection ----


def mention_bucket(n: int) -> str:
    return "1" if n == 1 else "2-3" if n <= 3 else "4+"


def stratified(
    pairs: list[Pair], articles: pd.DataFrame, n: int, seed: int = SEED
) -> list[Pair]:
    """n pairs spread over outlets first, then kind and mention count.

    Strata are (outlet, kind, mention bucket). Outlets are visited round-robin
    in a seeded order; at each visit the outlet gives one pair from its next
    stratum, so every outlet appears before any appears twice and each outlet
    cycles through its kinds and buckets.
    """
    rng = random.Random(seed)
    outlet = articles.set_index("id")["medium_code"]
    strata: dict[str, dict[tuple, list[Pair]]] = {}
    for p in pairs:
        key = (p.kind, mention_bucket(len(p.spans)))
        strata.setdefault(outlet[p.article_id], {}).setdefault(key, []).append(p)
    queues = {}
    for o, by_key in sorted(strata.items()):
        keys = sorted(by_key)
        rng.shuffle(keys)
        for k in keys:
            rng.shuffle(by_key[k])
        queues[o] = [by_key, keys, 0]
    order = sorted(queues)
    rng.shuffle(order)
    chosen: list[Pair] = []
    while len(chosen) < n and any(
        any(v) for q in queues.values() for v in q[0].values()
    ):
        for o in order:
            by_key, keys, i = queues[o]
            for step in range(len(keys)):
                k = keys[(i + step) % len(keys)]
                if by_key[k]:
                    chosen.append(by_key[k].pop())
                    queues[o][2] = (i + step + 1) % len(keys)
                    break
            if len(chosen) == n:
                break
    return chosen


# ------------------------------------------------------------------ calls ----


class UpstreamError(Exception):
    """A 200 response that carries an error instead of a completion."""


class Job:
    __slots__ = ("pair", "condition", "slot", "replicate", "key", "prompt", "leaks")

    def __init__(self, pair, condition, slot, replicate, key, prompt, leaks):
        self.pair, self.condition, self.slot = pair, condition, slot
        self.replicate, self.key, self.prompt, self.leaks = (
            replicate,
            key,
            prompt,
            leaks,
        )


def make_jobs(
    pairs: list[Pair],
    texts: dict[str, str],
    slots: dict[str, dict],
    replicate: int,
    codebook_sha: str,
) -> list[Job]:
    """Unmasked jobs for every pair first, then masked (spec § 3.7)."""
    jobs = []
    for condition in CONDITIONS:
        for p in pairs:
            prompt, leaks = build_user_prompt(texts[p.article_id], p, condition)
            for slot, model in slots.items():
                key = call_key(
                    p.article_id, p.entity, model["id"], condition, replicate,
                    codebook_sha, PROMPT_SHA,
                )  # fmt: skip
                jobs.append(Job(p, condition, slot, replicate, key, prompt, leaks))
    return jobs


def request_body(model: dict, system: str, user: str, reasoning: dict) -> dict:
    body = {
        "model": model["id"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": MAX_TOKENS,
        "response_format": RESPONSE_FORMAT,
    }
    if model["temperature"] is not None:
        body["temperature"] = model["temperature"]
    extra = {"reasoning": reasoning, "provider": PROVIDER, "usage": {"include": True}}
    return body | {"extra_body": extra}


class Scorer:
    def __init__(self, args, system: str, codebook_sha: str, run_id: str, store, meta):
        self.system, self.codebook_sha, self.run_id = system, codebook_sha, run_id
        self.store, self.meta = store, meta
        self.reasoning = {
            slot: REASONING[args.reasoning.get(slot, "enabled")] for slot in args.slots
        }
        self.slots = args.slots
        self.gates = {s: asyncio.Semaphore(args.concurrency) for s in args.slots}
        self.client = openai.AsyncOpenAI(
            base_url=OPENROUTER,
            api_key=os.environ["OPENROUTER_API_KEY"],
            max_retries=0,
            timeout=TIMEOUT,
        )
        self.buffer: list[dict] = []
        self.stats: Counter = Counter()
        self.cost = 0.0
        self.reasoning_tokens: Counter = Counter()
        self.lock = asyncio.Lock()
        self.t0 = time.monotonic()
        self.total = 0

    async def call(self, job: Job) -> tuple[dict | None, str | None, int]:
        """(response json, api error, attempts). Retries 429/5xx/timeouts/bad JSON."""
        body = request_body(
            self.slots[job.slot], self.system, job.prompt, self.reasoning[job.slot]
        )
        last_err, response = None, None
        for attempt in range(1, ATTEMPTS + 1):
            try:
                async with self.gates[job.slot]:
                    resp = await self.client.chat.completions.create(**body)
                response = resp.model_dump()
                if response.get("error") or not response.get("choices"):
                    # OpenRouter can answer 200 with an error object from upstream.
                    raise UpstreamError(str(response.get("error"))[:300])
                content = (response.get("choices") or [{}])[0].get("message", {})
                validate_json = validate(content.get("content"), "")
                if validate_json.error and validate_json.error.startswith("unparsable"):
                    last_err = None  # a content error, not an API error
                    if attempt < ATTEMPTS:
                        self.stats["retry_unparsable"] += 1
                        await asyncio.sleep(2**attempt + random.random())
                        continue
                return response, None, attempt
            except openai.RateLimitError as e:
                last_err = f"api: 429 {str(e)[:200]}"
                self.stats[f"429_{job.slot}"] += 1
            except openai.APIStatusError as e:
                last_err = f"api: {e.status_code} {str(e)[:200]}"
                if e.status_code < 500 and e.status_code not in (408, 409):
                    return None, last_err, attempt
            except (openai.APITimeoutError, openai.APIConnectionError) as e:
                last_err = f"api: {type(e).__name__} {str(e)[:200]}"
            except UpstreamError as e:
                last_err = f"api: upstream {e}"
            except openai.APIError as e:
                last_err = f"api: {str(e)[:200]}"
            except ValueError as e:  # the SDK failing to decode a broken body
                last_err = f"api: decode {str(e)[:200]}"
            if attempt < ATTEMPTS:
                await asyncio.sleep(2 ** (attempt + 1) + random.random() * 2)
        return response, last_err, ATTEMPTS

    def row(self, job: Job, response: dict | None, api_err: str | None, attempts: int):
        p = job.pair
        usage = (response or {}).get("usage") or {}
        content = None
        if response and response.get("choices"):
            content = response["choices"][0].get("message", {}).get("content")
        sent = article_of_prompt(job.prompt)
        parsed = validate(content, sent) if api_err is None else None
        error = api_err or parsed.error
        if parsed is None or (parsed.error and parsed.error.startswith("unparsable")):
            label = is_na = quotes = cues = n_q = n_qv = None
        else:
            label, is_na, quotes, cues = (
                parsed.label,
                parsed.is_na,
                parsed.quotes,
                parsed.cues,
            )
            n_q, n_qv = parsed.n_quotes, parsed.n_quotes_valid
            if parsed.error:
                label = is_na = None
        details = usage.get("completion_tokens_details") or {}
        model = self.slots[job.slot]
        v2 = {
            "cues": cues,
            "n_quotes": n_q,
            "n_quotes_valid": n_qv,
            "leak_count": job.leaks,
            "replicate": job.replicate,
            "prompt_sha": PROMPT_SHA,
            "model_id": model["id"],
            "medium_code": self.meta[p.article_id]["medium_code"],
            "pubtime": self.meta[p.article_id]["pubtime"],
            "kind": p.kind,
            "reasoning": self.reasoning[job.slot],
            "attempts": attempts,
            "cost": usage.get("cost"),
            "reasoning_tokens": details.get("reasoning_tokens"),
        }
        return {
            "key": job.key,
            "run_id": self.run_id,
            "article_id": p.article_id,
            "entity": p.entity,
            "model": job.slot,
            "served_model": (response or {}).get("model"),
            "provider": (response or {}).get("provider"),
            "condition": job.condition,
            "codebook_sha": self.codebook_sha,
            "label": label,
            "is_na": is_na,
            "quotes": quotes,
            "quotes_valid": None if n_qv is None else n_qv > 0,
            "raw": {"response": response, "api_error": api_err, "_v2": v2},
            "tokens_in": usage.get("prompt_tokens"),
            "tokens_out": usage.get("completion_tokens"),
            "error": error,
        }

    async def run_job(self, job: Job) -> None:
        response, api_err, attempts = await self.call(job)
        row = self.row(job, response, api_err, attempts)
        async with self.lock:
            self.buffer.append(row)
            self.cost += row["raw"]["_v2"]["cost"] or 0.0
            rt = row["raw"]["_v2"]["reasoning_tokens"] or 0
            self.reasoning_tokens[job.slot] += rt
            kind = (
                "ok"
                if row["error"] is None
                else ("api_error" if api_err else "invalid")
            )
            self.stats[f"{job.slot}/{job.condition}/{kind}"] += 1
            self.stats["done"] += 1
            if len(self.buffer) >= 50:
                await self.flush()
            if self.stats["done"] % 200 == 0:
                self.progress()

    async def flush(self) -> None:
        rows, self.buffer = self.buffer, []
        await asyncio.to_thread(self.store.upsert_calls, rows)

    def progress(self) -> None:
        mins = (time.monotonic() - self.t0) / 60
        errs = {
            k: v
            for k, v in sorted(self.stats.items())
            if "error" in k or "invalid" in k or k.startswith("429")
        }
        print(
            f"[{datetime.now(UTC):%H:%M:%S}] {self.stats['done']}/{self.total} "
            f"in {mins:.1f} min, cost ${self.cost:.3f}, {errs}",
            flush=True,
        )

    async def run(self, jobs: list[Job]) -> None:
        self.total = len(jobs)
        # One condition at a time, so a partial run already holds all of unmasked.
        for condition in CONDITIONS:
            batch = [j for j in jobs if j.condition == condition]
            await asyncio.gather(*(self.run_job(j) for j in batch))
            async with self.lock:
                await self.flush()
        self.progress()


# ------------------------------------------------------------------- main ----


def dry_run(pairs: list[Pair], texts: dict[str, str], system: str) -> None:
    """Build every prompt, assert the masking, and print three for review."""
    leaks = []
    for p in pairs:
        prompt, n = build_user_prompt(texts[p.article_id], p, "masked")
        masked = article_of_prompt(prompt)
        original = texts[p.article_id]
        # Every span of the target is gone: the masked text is the original with
        # exactly these spans replaced, so rebuilding it must give it back.
        rebuilt, offset = [], 0
        for s, e in merge_spans(list(p.spans)):
            rebuilt.append(original[offset:s])
            offset = e
        rebuilt.append(original[offset:])
        assert masked == MASKS[p.kind].join(rebuilt), (p.article_id, p.entity)
        assert masked.count(MASKS[p.kind]) >= len(p.spans), (p.article_id, p.entity)
        build_user_prompt(original, p, "unmasked")
        leaks.append(n)
    print(f"Masking checked on {len(pairs):,} pairs: every target span replaced.")
    s = pd.Series(leaks)
    print(f"leak_count > 0 in {(s > 0).sum():,} pairs ({(s > 0).mean():.1%}); "
          f"max {s.max()}")  # fmt: skip

    def pick(kind: str) -> Pair:
        cands = [
            p
            for p in pairs
            if p.kind == kind
            and 2 <= len(p.spans) <= 4
            and len(texts[p.article_id]) < 2500
            and len(p.spellings) > 1
        ]
        return sorted(cands, key=lambda p: (p.article_id, p.entity))[0]

    examples = [
        ("unmasked", pick("person")),
        ("masked", pick("person")),
        ("masked", pick("organization")),
    ]
    print(f"\ncodebook_sha {sha256(system)}  prompt_sha {PROMPT_SHA}")
    print(f"\n===== SYSTEM ({len(system):,} chars) =====\n{system}")
    for condition, p in examples:
        prompt, n = build_user_prompt(texts[p.article_id], p, condition)
        print(f"\n===== USER: {condition} {p.kind} {p.entity} ({p.label}) in "
              f"{p.article_id}, leak_count={n} =====\n{prompt}")  # fmt: skip


def revalidate(pairs: list[Pair], texts: dict[str, str], codebook_sha: str) -> None:
    """Re-apply the current validity rules to every stored response.

    Calls nothing. A row whose verdict changes (error, label, is_na, valid
    quote count) is updated in place and flagged `raw._v2.revalidated`. Used
    once, when the quote check learnt to ignore soft hyphens after the pilot.
    """
    from mediapos.tone_store import ToneStore

    store = ToneStore()
    by_pair = {(p.article_id, p.entity): p for p in pairs}
    cols = "key, article_id, entity, condition, label, is_na, error, raw"
    seen, changed = 0, []
    for r in store.rows(cols, codebook_sha):
        seen += 1
        raw = r["raw"]
        if raw.get("api_error") or not raw.get("response"):
            continue
        prompt, _ = build_user_prompt(
            texts[r["article_id"]],
            by_pair[(r["article_id"], r["entity"])],
            r["condition"],
        )
        content = raw["response"]["choices"][0]["message"].get("content")
        new = validate(content, article_of_prompt(prompt))
        if new.error and new.error.startswith("unparsable"):
            continue
        label = None if new.error else new.label
        is_na = None if new.error else new.is_na
        old = (r["error"], r["label"], r["is_na"], raw["_v2"].get("n_quotes_valid"))
        if old == (new.error, label, is_na, new.n_quotes_valid):
            continue
        v2 = raw["_v2"] | {"n_quotes_valid": new.n_quotes_valid, "revalidated": True}
        update = {
            "error": new.error,
            "label": label,
            "is_na": is_na,
            "quotes_valid": new.n_quotes_valid > 0,
            "raw": raw | {"_v2": v2},
        }
        store.sb.table("tone_calls").update(update).eq("key", r["key"]).execute()
        changed.append(
            (r["key"][:12], old, (new.error, label, is_na, new.n_quotes_valid))
        )
    print(f"Revalidated {seen:,} rows; {len(changed)} changed verdict:")
    for c in changed:
        print(f"  {c[0]}: {c[1]} -> {c[2]}")


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--pilot", type=int, metavar="N")
    mode.add_argument("--all", action="store_true")
    mode.add_argument("--replicates", type=int, metavar="N")
    mode.add_argument("--pair", nargs=2, metavar=("ARTICLE_ID", "ENTITY"))
    mode.add_argument("--revalidate", action="store_true")
    ap.add_argument("--concurrency", type=int, default=8, help="per model")
    ap.add_argument(
        "--models",
        default="haiku,mistral,qwen",
        help="comma-separated slots; luna is the qwen stand-in",
    )
    ap.add_argument(
        "--reasoning",
        default="",
        help="slot=effort-none,... to switch a slot to the fallback reasoning switch",
    )
    ap.add_argument("--retry-errors", action="store_true")
    ap.add_argument("--seed", type=int, default=SEED)
    args = ap.parse_args()
    known = MODELS | STANDIN
    args.slots = {s: known[s] for s in args.models.split(",")}
    args.reasoning = dict(kv.split("=") for kv in args.reasoning.split(",") if kv)
    return args


def main() -> None:
    load_dotenv()
    args = parse_args()
    manifest = fetch_tone_inputs(INPUTS)
    print(
        "Inputs checked:",
        ", ".join(f"{k} {v['rows']:,}" for k, v in manifest["files"].items()),
    )
    articles = pd.read_parquet(INPUTS / "articles.parquet")
    mentions = pd.read_parquet(INPUTS / "mentions.parquet")
    entities = pd.read_parquet(INPUTS / "entities.parquet")
    texts = dict(zip(articles["id"], articles["text"], strict=True))
    pairs = build_pairs(mentions, entities)
    assert len(pairs) == 3_077, len(pairs)
    system = codebook_text()
    codebook_sha = sha256(system)

    if args.dry_run:
        dry_run(pairs, texts, system)
        return
    if args.revalidate:
        revalidate(pairs, texts, codebook_sha)
        return

    replicate = 0
    if args.pair:
        pairs = [p for p in pairs if (p.article_id, p.entity) == tuple(args.pair)]
        assert len(pairs) == 1, args.pair
        label = "pair"
    elif args.pilot:
        pairs, label = (
            stratified(pairs, articles, args.pilot, args.seed),
            f"pilot{args.pilot}",
        )
    elif args.replicates:
        pairs = stratified(pairs, articles, args.replicates, args.seed)
        replicate, label = 1, f"replicates{args.replicates}"
    else:
        label = "all"

    from mediapos.tone_store import ToneStore

    store = ToneStore()
    jobs = make_jobs(pairs, texts, args.slots, replicate, codebook_sha)
    existing = store.existing_keys(codebook_sha)
    todo = [j for j in jobs if j.key not in existing]
    if args.retry_errors:
        api_failed = {r["key"] for r in store.rows("key, error", codebook_sha)
                      if r["error"] and r["error"].startswith("api:")}  # fmt: skip
        todo += [j for j in jobs if j.key in api_failed]
    print(f"{len(pairs):,} pairs, {len(jobs):,} calls planned, "
          f"{len(jobs) - len(todo):,} already stored, {len(todo):,} to run "
          f"(codebook {codebook_sha[:12]}, prompt {PROMPT_SHA[:12]}, "
          f"replicate {replicate})")  # fmt: skip
    if not todo:
        return

    run_id = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{label}-{uuid.uuid4().hex[:6]}"
    meta = {
        r.id: {"medium_code": r.medium_code, "pubtime": r.pubtime.isoformat()}
        for r in articles.itertuples()
    }
    models = {
        s: m | {"reasoning": args.reasoning.get(s, "enabled")}
        for s, m in args.slots.items()
    }
    store.start_run(
        run_id,
        git_commit(),
        codebook_sha,
        models | {"_mode": label, "_concurrency": args.concurrency},
    )
    scorer = Scorer(args, system, codebook_sha, run_id, store, meta)
    status = "failed"
    try:
        asyncio.run(scorer.run(todo))
        status = "done"
    finally:
        counts = dict(scorer.stats) | {
            "cost_usd": round(scorer.cost, 4),
            "reasoning_tokens": dict(scorer.reasoning_tokens),
        }
        store.finish_run(run_id, status, counts)
        print(f"run {run_id} {status}: {counts}", flush=True)
    sys.exit(0 if status == "done" else 1)


if __name__ == "__main__":
    main()
