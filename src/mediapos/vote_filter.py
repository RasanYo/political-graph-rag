# ruff: noqa: E501  (the codebook prompt is kept as written, one paragraph per line group)
"""Vote filter: is an article mainly about one proposal of a voting day?

Spec: docs/vote_filter_spec.md. Stage 1 is a keyword pre-filter (recall),
stage 2 one LLM call per (article, voting day) (precision). This module holds
what both scripts share: the codebook (system prompt), the output schema, the
keyword normaliser and matcher, the label cache and the capped labeller.

The codebook examples are invented. No article text from the corpus appears in
this file, and nothing here prints or logs article text.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import anthropic
import pandas as pd

from .config import DATA_INTERIM

# ------------------------------------------------------------------ fixed ----

WINDOW_BEFORE_DAYS = 56
WINDOW_AFTER_DAYS = 3
CUTS = (4_000, 2_000)
HAIKU = "claude-haiku-5-5"
OPUS = "claude-opus-5-5"
# USD per million tokens, list price on 2026-12-04 (claude-api skill, cached
# 2026-11-03). Cache reads bill at 0.1x input, cache writes (5 min) at 1.25x.
PRICES = {HAIKU: {"in": 0.10, "out": 0.50}, OPUS: {"in": 4.00, "out": 20.00}}
CACHE_READ_FACTOR = 0.1
CACHE_WRITE_FACTOR = 1.25

NEGATIVE_CATEGORIES = ("passing", "context", "roundup", "page")
# `other_proposal` of the spec is not a model output: one call covers every
# proposal of the day, so an article whose main subject is proposal Y is
# `main == Y`, and it is `other_proposal` from the point of view of every
# other proposal X of that day.

LABEL_CACHE = DATA_INTERIM / "vote_filter" / "labels.jsonl"

SYSTEM = """You classify Swiss news articles (German or French) around a federal voting day.

You get the list of federal proposals decided on one voting day, each with an id and its \
titles, and one article: its headline, its subhead and the beginning of its body. Decide \
what the article is MAINLY about.

An article is about proposal X when X is its main subject: the campaign on X, its actors \
and their arguments, polls on X, the result of X and reactions to it, or the stakes of X \
as they bear on the vote. Judge the article as a whole, as a reader would: what is it \
written about? Being mentioned, even several times, does not make X the main subject.

Answer with:
- "main": the id of the proposal that is the main subject, exactly as given in the list; \
or "roundup"; or "none".
- "category": null when "main" is a proposal id; otherwise one of the categories below.

Use "roundup" (category "roundup") when the article covers several proposals of the same \
voting day side by side and none of them dominates: a results overview, a "what is at \
stake on Sunday" piece, a voting guide. If one proposal clearly takes most of the article \
and the others are only listed, answer that proposal's id.

Use "none" with one of these categories when no proposal of the day is the main subject:
- "passing": the article is on another subject and mentions a proposal along the way.
- "context": the article is on a wider topic a proposal belongs to, not on the vote \
itself (for instance relations with the EU in general, not the vote on one EU-related \
initiative; a long-running policy debate with no focus on the ballot).
- "page": not an article but a service page: an agenda, a list of party \
recommendations, a results table, a reader-letter page, a TV listing.

Invented examples (not from any real outlet):
- Proposals 901 "Bicycle law" and 902 "Pension reform". Headline "Cyclists' lobby \
launches poster campaign for the bicycle law"; the body reports the campaign and the \
arguments of both camps. -> {"main": "901", "category": null}
- Same day. Headline "What is at stake this Sunday"; the body gives one paragraph each to \
the bicycle law and the pension reform. -> {"main": "roundup", "category": "roundup"}
- Same day. Headline "City council approves new tram line"; one sentence notes that the \
bicycle law is also on the ballot. -> {"main": "none", "category": "passing"}
- Same day. Headline "Why the pension system needs money by 2030"; a general piece on \
the pension system's finances, the ballot not discussed. -> {"main": "none", "category": "context"}
- Same day. Headline "Pension reform: the yes camp loses ground in the latest poll". \
-> {"main": "902", "category": null}
- Same day. Headline "Voting recommendations of the parties"; a table of yes/no \
recommendations. -> {"main": "none", "category": "page"}

The article may be in German or French; the titles are given in the article's language. \
Answer only with the JSON object."""

LABEL_SCHEMA: dict[str, Any] = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "main": {"type": "string"},
            "category": {
                "anyOf": [
                    {"type": "string", "enum": list(NEGATIVE_CATEGORIES)},
                    {"type": "null"},
                ]
            },
        },
        "required": ["main", "category"],
        "additionalProperties": False,
    },
}

USER_TEMPLATE_VERSION = 1


def prompt_hash(system: str = SYSTEM) -> str:
    """Anything that changes the answer, except model and cut (keyed apart)."""
    blob = json.dumps([system, LABEL_SCHEMA, USER_TEMPLATE_VERSION], sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


# ---------------------------------------------------------- voting days ----


@dataclass(frozen=True)
class Proposal:
    anr: str
    title_short: dict[str, str]  # language -> short title
    title_official: dict[str, str]


@dataclass(frozen=True)
class VotingDay:
    day: date
    proposals: tuple[Proposal, ...]

    @property
    def window(self) -> tuple[date, date]:
        return (
            self.day - timedelta(days=WINDOW_BEFORE_DAYS),
            self.day + timedelta(days=WINDOW_AFTER_DAYS),
        )

    @property
    def ids(self) -> tuple[str, ...]:
        return tuple(p.anr for p in self.proposals)


def voting_days(swissvotes_csv: Path, start: str, end: str) -> list[VotingDay]:
    """Every federal voting day in [start, end] with its proposals' titles."""
    sv = pd.read_csv(swissvotes_csv, sep=";", dtype=str)
    sv["d"] = pd.to_datetime(sv["datum"], dayfirst=True)
    sv = sv[(sv["d"] >= start) & (sv["d"] <= end)].sort_values(["d", "anr"])
    days = []
    for d, grp in sv.groupby("d"):
        props = tuple(
            Proposal(
                anr=str(r.anr).strip(),
                title_short={"de": r.titel_kurz_d, "fr": r.titel_kurz_f},
                title_official={"de": r.titel_off_d, "fr": r.titel_off_f},
            )
            for r in grp.itertuples()
        )
        days.append(VotingDay(d.date(), props))
    return days


# ------------------------------------------------------------- keywords ----

_QUOTES = str.maketrans(
    {
        "«": " ", "»": " ", "„": " ", "“": " ", "”": " ", "‹": " ", "›": " ",
        '"': " ", "’": "'", "‘": "'", "`": "'", "–": "-", "—": "-", "‑": "-",
        "­": "", "\xa0": " ",
    }
)  # fmt: skip


def normalise(text: str) -> str:
    """Casefold, NFC, guillemets dropped, apostrophes and dashes unified."""
    text = unicodedata.normalize("NFC", text or "").translate(_QUOTES).casefold()
    return re.sub(r"\s+", " ", text)


def keyword_pattern(keywords: Iterable[str]) -> re.Pattern[str]:
    """One regex for a set of keywords: whole-word, normalised, longest first.

    A keyword must start a word (no letter or digit just before it) and must
    not run into a digit after it; letters may follow, so German and French
    inflections and compounds match ("Begrenzungsinitiativen",
    "Begrenzungsinitiative-Gegner").
    Spaces and hyphens in a keyword each match any run of spaces and hyphens
    ("AHV 21" matches "AHV-21").
    """
    parts = []
    for kw in sorted(
        {normalise(k).strip() for k in keywords if k}, key=len, reverse=True
    ):
        if not kw:
            continue
        esc = re.escape(kw).replace(r"\ ", r"[-\s]+").replace(r"\-", r"[-\s]+")
        parts.append(esc)
    return re.compile(r"(?<![\w])(?:" + "|".join(parts) + r")(?!\d)")


# ---------------------------------------------------------- the message ----


def user_message(
    day: VotingDay, language: str, head: str, subhead: str, body: str, cut: int
) -> str:
    lang = language if language in ("de", "fr") else "de"
    lines = [f"Voting day: {day.day.isoformat()}", "Proposals decided that day:"]
    for p in day.proposals:
        lines.append(
            f'- id "{p.anr}": {p.title_short[lang]} ({p.title_official[lang]})'
        )
    lines += [
        "",
        "Article",
        f"Headline: {head or ''}",
        f"Subhead: {subhead or ''}",
        f"Body (first {cut:,} characters):",
        (body or "")[:cut],
    ]
    return "\n".join(lines)


def parse_label(raw: str, day: VotingDay) -> tuple[str, str | None, bool]:
    """(main, category, valid). Invalid answers become ('invalid', None, False)."""
    try:
        obj = json.loads(raw)
        main, cat = str(obj["main"]).strip(), obj["category"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return "invalid", None, False
    if main in day.ids:
        return main, None, True
    if main == "roundup":
        return "roundup", "roundup", True
    if main == "none" and cat in ("passing", "context", "page"):
        return "none", cat, True
    if main == "none":
        return "none", None, False
    return "invalid", None, False


# ---------------------------------------------------------------- cache ----


def cache_key(article_id: str, day: date, model: str, cut: int, phash: str) -> str:
    return f"{article_id}|{day.isoformat()}|{model}|{cut}|{phash}"


def load_cache(path: Path = LABEL_CACHE) -> dict[str, dict]:
    if not path.exists():
        return {}
    out = {}
    for line in path.read_text().splitlines():
        if line:
            r = json.loads(line)
            out[r["key"]] = r
    return out


def call_cost(model: str, usage: dict[str, int]) -> float:
    p = PRICES[model]
    return (
        usage["input_tokens"] * p["in"]
        + usage["cache_read_input_tokens"] * p["in"] * CACHE_READ_FACTOR
        + usage["cache_creation_input_tokens"] * p["in"] * CACHE_WRITE_FACTOR
        + usage["output_tokens"] * p["out"]
    ) / 1e6


# -------------------------------------------------------------- labeller ----


@dataclass
class Job:
    article_id: str
    day: VotingDay
    language: str
    head: str
    subhead: str
    body: str


@dataclass
class RunStats:
    calls: int = 0
    usd: float = 0.0
    input_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output_tokens: int = 0
    rate_limited: int = 0
    errors: list[str] = field(default_factory=list)
    stopped_by_cap: bool = False
    stopped_by_clock: bool = False
    seconds: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        total_in = self.input_tokens + self.cache_read + self.cache_write
        return {
            "calls": self.calls,
            "usd": round(self.usd, 4),
            "input_tokens": self.input_tokens,
            "cache_read_input_tokens": self.cache_read,
            "cache_creation_input_tokens": self.cache_write,
            "output_tokens": self.output_tokens,
            "cached_share": round(self.cache_read / total_in, 4) if total_in else None,
            "rate_limited": self.rate_limited,
            "n_errors": len(self.errors),
            "errors_sample": self.errors[:10],
            "stopped_by_cap": self.stopped_by_cap,
            "stopped_by_clock": self.stopped_by_clock,
            "seconds": round(self.seconds, 1),
        }


def request_params(model: str, system: str, message: str) -> dict[str, Any]:
    params: dict[str, Any] = {
        "model": model,
        "system": [
            {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
        ],
        "messages": [{"role": "user", "content": message}],
    }
    if model == HAIKU:
        # Lowest setting the API offers: thinking off (allowed at effort <= high).
        params |= {
            "max_tokens": 128,
            "thinking": {"type": "disabled"},
            "output_config": {"effort": "low", "format": LABEL_SCHEMA},
        }
    else:
        # Opus 5.5 cannot disable thinking; effort low is its lowest setting.
        params |= {
            "max_tokens": 4_000,
            "output_config": {"effort": "low", "format": LABEL_SCHEMA},
        }
    return params


async def label(
    jobs: list[Job],
    *,
    model: str,
    cut: int,
    system: str = SYSTEM,
    cap_usd: float,
    spent_before: float = 0.0,
    concurrency: int = 16,
    deadline: float | None = None,
    cache_path: Path = LABEL_CACHE,
    run_tag: str = "",
    progress_every: int = 0,
) -> RunStats:
    """Label every job not yet in the cache. Hard stop at `cap_usd` total spend.

    `spent_before` is what this budget already paid (earlier runs). A call is
    started only if the spend so far plus a worst-case call stays under the cap.
    Rate limits are retried with back-off (the SDK first, then here), never
    counted as failures. Each label is appended to the cache as soon as it
    exists. Prints counts only.
    """
    phash = prompt_hash(system)
    cached = load_cache(cache_path)
    todo = [
        j
        for j in jobs
        if cache_key(j.article_id, j.day.day, model, cut, phash) not in cached
    ]
    stats = RunStats()
    if not todo:
        return stats
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    p = PRICES[model]
    worst_call = (
        6_000 * p["in"] + request_params(model, system, "")["max_tokens"] * p["out"]
    ) / 1e6
    gate = asyncio.Semaphore(concurrency)
    lock = asyncio.Lock()
    start = time.monotonic()
    in_flight_reserve = 0.0

    async def one(client: anthropic.AsyncAnthropic, job: Job, sink) -> None:
        nonlocal in_flight_reserve
        async with gate:
            async with lock:
                if spent_before + stats.usd + in_flight_reserve + worst_call > cap_usd:
                    stats.stopped_by_cap = True
                    return
                if deadline is not None and time.monotonic() > deadline:
                    stats.stopped_by_clock = True
                    return
                in_flight_reserve += worst_call
            message = user_message(
                job.day, job.language, job.head, job.subhead, job.body, cut
            )
            params = request_params(model, system, message)
            response = None
            backoff = 5.0
            try:
                for _ in range(20):
                    try:
                        response = await client.messages.create(**params)
                        break
                    except anthropic.RateLimitError:
                        stats.rate_limited += 1
                        await asyncio.sleep(backoff)
                        backoff = min(backoff * 2, 120)
                    except anthropic.InternalServerError:
                        await asyncio.sleep(backoff)
                        backoff = min(backoff * 2, 120)
            except (anthropic.APIStatusError, anthropic.APIConnectionError) as e:
                stats.errors.append(f"{job.article_id}: {type(e).__name__}")
            finally:
                async with lock:
                    in_flight_reserve -= worst_call
            if response is None:
                if not stats.errors or not stats.errors[-1].startswith(job.article_id):
                    stats.errors.append(f"{job.article_id}: gave up after retries")
                return
            u = response.usage
            usage = {
                "input_tokens": u.input_tokens or 0,
                "cache_read_input_tokens": u.cache_read_input_tokens or 0,
                "cache_creation_input_tokens": u.cache_creation_input_tokens or 0,
                "output_tokens": u.output_tokens or 0,
            }
            usd = call_cost(model, usage)
            text = next((b.text for b in response.content if b.type == "text"), "")
            main, cat, valid = parse_label(text, job.day)
            if response.stop_reason not in ("end_turn",):
                main, cat, valid = "invalid", None, False
            async with lock:
                stats.calls += 1
                stats.usd += usd
                stats.input_tokens += usage["input_tokens"]
                stats.cache_read += usage["cache_read_input_tokens"]
                stats.cache_write += usage["cache_creation_input_tokens"]
                stats.output_tokens += usage["output_tokens"]
                sink.write(
                    json.dumps(
                        {
                            "key": cache_key(
                                job.article_id, job.day.day, model, cut, phash
                            ),
                            "id": job.article_id,
                            "voting_day": job.day.day.isoformat(),
                            "model": model,
                            "cut": cut,
                            "prompt_hash": phash,
                            "main": main,
                            "category": cat,
                            "valid": valid,
                            "stop_reason": response.stop_reason,
                            "usd": usd,
                            "run_tag": run_tag,
                            **usage,
                        }
                    )
                    + "\n"
                )
                sink.flush()
                if progress_every and stats.calls % progress_every == 0:
                    el = time.monotonic() - start
                    print(
                        f"  [{run_tag}] {stats.calls:,}/{len(todo):,} calls, "
                        f"${stats.usd:.3f}, {stats.calls / el:.1f} calls/s, "
                        f"429s {stats.rate_limited}",
                        flush=True,
                    )

    async with anthropic.AsyncAnthropic(max_retries=4) as client:
        with cache_path.open("a") as sink:
            async with asyncio.TaskGroup() as tg:
                for job in todo:
                    tg.create_task(one(client, job, sink))
    stats.seconds = time.monotonic() - start
    return stats


def labels_frame(
    model: str, cut: int, phash: str, cache_path: Path = LABEL_CACHE
) -> pd.DataFrame:
    rows = [
        r
        for r in load_cache(cache_path).values()
        if r["model"] == model and r["cut"] == cut and r["prompt_hash"] == phash
    ]
    return pd.DataFrame(rows)


# Prompt versions written on the dev half (spec: at most 3 revisions). Index =
# version. The frozen version is recorded in data/out/vote_filter.json.
# Version 1 (dev v0: precision 0.832, recall 0.871; false positives in the
# passing and framework tiers). Adds a test for passing and context articles.
SYSTEM_V1 = SYSTEM.replace(
    """Answer with:""",
    """Two tests before answering a proposal id:
1. Remove the proposal from the article in your mind. If the article still has its \
subject (a person, a party, a policy area, an event, an institution, a negotiation) \
and only loses a mention, a quote or a side remark, the proposal is NOT the main \
subject: "passing".
2. An article on a policy area or on a negotiation that the proposal belongs to is \
about that proposal only if it reports on the vote itself: the campaign, the arguments \
for or against the proposal, the expected or actual result. If it discusses the policy \
area in general and refers to the vote as one consequence or one element of \
background, the answer is "none" with "context".

Answer with:""",
)
assert SYSTEM_V1 != SYSTEM

# Version 2 (dev v1: precision 0.855, recall 0.895, 4 invalid answers "none"
# without a category). Category made explicit for "none"; a third test on
# where the proposal appears.
SYSTEM_V2 = SYSTEM_V1.replace(
    """Answer with:""",
    """3. Look at where the proposal appears. When neither the headline, nor the subhead, \
nor the first paragraph is about the proposal, it is rarely the main subject; answer \
its id only if most of the article is nevertheless about it.

Answer with:""",
).replace(
    """- "category": null when "main" is a proposal id; otherwise one of the categories below.""",
    """- "category": null when "main" is a proposal id; "roundup" when "main" is "roundup"; \
when "main" is "none", always one of "passing", "context" or "page", never null.""",
)
assert SYSTEM_V2.count("3. Look at where") == 1 and "never null" in SYSTEM_V2

PROMPT_VERSIONS: list[str] = [SYSTEM, SYSTEM_V1, SYSTEM_V2]
