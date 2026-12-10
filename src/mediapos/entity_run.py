"""Entities in the 2021 vote-filtered articles, linked to Wikidata (docs/ner_spec.md).

German and French. Reuses the A-631 machinery without touching its prompts or
caches: `mediapos.ner` (pieces, untag, align, name table, fill_repeats),
`mediapos.actors` (names inside an article) and `mediapos.linking` (Wikidata
cache, candidate summaries, the rule). What is new here:

- bilingual 2021 prompts for tagging, linking and the article role;
- one model interface for OpenRouter (zero-data-retention endpoints only) and
  for the Anthropic reference, with every call cached on disk and priced;
- a hard budget: a call that could take the total past the cap is never sent;
- the French lexicon of `mediapos.actors` (titles, articles, ballot words, stop
  words), applied only to French articles, so German behaviour is unchanged.

No article text is written to logs. Mentions with their surface strings stay
in `data/interim/ner/`.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import json
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic
import httpx
import numpy as np
import pandas as pd
import requests
from dotenv import load_dotenv
from spacy.lang.fr.stop_words import STOP_WORDS as STOP_WORDS_FR

from . import actors as actors_mod
from .actors import actors_from_mentions, key
from .config import DATA_INTERIM, REPO_ROOT
from .linking import (
    GENERIC_ORGS,
    USER_AGENT,
    WIKIDATA_CACHE,
    WikidataCache,
    contexts,
    rule_pick,
    summarize,
)
from .ner import (
    TAG,
    TAG_MAX_LOST,
    TAG_PATCH_DEPTH,
    TAG_PIECE_WORDS,
    TAG_RETRIES,
    align,
    chunks,
    fill_repeats,
    table_lines,
    untag,
    update_names,
)

WORK = DATA_INTERIM / "ner"
LOGS = WORK / "logs"
SEED = 0
SLICE_PER_LANGUAGE = 100
BUDGET_USD = 20.0

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEEPSEEK = "deepseek/deepseek-v4.1-flash-1017"
GEMINI = "google/gemini-2.5-flash-lite"
HAIKU = "claude-haiku-5-5"
CANDIDATES = (DEEPSEEK, GEMINI, HAIKU)  # spec order, cheapest output first
REFERENCE = HAIKU
HAIKU_PRICE = (0.10, 0.50)  # $ per million tokens in / out (spec, 2026-12-04)
OPENROUTER_PROVIDER = {"zdr": True, "data_collection": "deny", "sort": "price"}
CONCURRENCY = {DEEPSEEK: 32, GEMINI: 32, HAIKU: 10}
WIKIDATA_PACE = 0.35  # about 170 a minute, under the 200 a minute of an identified client
RESERVE_USD = 0.02  # held per call in flight, so concurrent calls cannot pass the cap

# ------------------------------------------------------------------ prompts --

TAG_SYSTEM = """You mark named entities in one piece of a Swiss news article. The article \
is written in German or in French.

Copy the piece exactly, character for character, and wrap every mention of a person or \
an organization in a tag: <e id="P1">...</e> for persons, <e id="O1">...</e> for \
organizations. Change nothing else: no corrections, no translation, no added or removed \
characters, spaces, line breaks or punctuation. Output only the tagged piece.

Same entity, same id. You get the table of entities already found earlier in the \
article: reuse those ids, also when the entity is written differently ("Brunner" after \
"Lukas Brunner", "des Gewerbeverbands" after "Gewerbeverband", "Dupraz" after \
"Claire Dupraz"). A new entity gets the next free number: P for persons, O for \
organizations.

What to tag:
- full names, surnames or first names alone, abbreviations, and names in any \
grammatical form;
- a party or organization abbreviation inside a compound word, or used as an \
adjective, tagged on its own: <e id="O1">FDP</e>-Chefin, <e id="O2">SVP</e>-Initiative, \
l'aile <e id="O3">UDC</e>, les élus <e id="O4">PLR</e>;
- organizations include political parties, government bodies (Bundesrat, Parlament, \
Nationalrat; Conseil fédéral, Parlement, Conseil national), companies, associations, \
unions, media outlets and international bodies such as the EU or l'UE.

What not to tag: pronouns; role words without a name ("die Bundesrätin", "la conseillère \
fédérale"); a title before a name, which stays outside the tag (Bundesrätin \
<e id="P2">Petra Muster</e>, le conseiller fédéral <e id="P3">Marc Rochat</e>); an \
article or elided article before a name, which stays outside the tag \
(l'<e id="O5">UDC</e>, de l'<e id="O6">Union syndicale suisse</e>); places; events; \
laws and ballot proposals; the journalist who wrote the article.

Tags are never nested."""

LINK_SYSTEM = """You link names from Swiss news coverage in German and French (2021, around \
that year's federal popular votes) to their Wikidata entry.

You get the name, how it is written in the articles, sentences where it appears, and \
Wikidata candidates. Answer with the candidate that is the entity the sentences mean. \
Answer "none" if no candidate is that entity, for instance a namesake from another \
country or another field."""

NAME_SYSTEM = """You name entities from Swiss news coverage in German and French (2021, \
around that year's federal popular votes).

You get a name, how it is written in the articles, and sentences where it appears. Give \
the entity's full official name in the nominative, as its German or French Wikipedia \
article would be titled: "Sozialdemokratische Partei der Schweiz" for "SP", "Parti \
socialiste suisse" for "PS", "Ignazio Cassis" for "Cassis", "Cour de justice de l'Union \
européenne" for "CJUE". Answer "unknown" if the sentences do not tell which entity it is."""

ROLE_SYSTEM = """You judge the role of named entities in one Swiss news article about a \
federal popular vote. The article is in German or in French.

You get the proposal the article is about, the list of entities named in the article \
(persons and organizations, each with an id) and the full article. For each entity of \
the list, answer:

- "participant": in this article the entity acts in the campaign on this proposal. It \
takes or defends a position on the proposal, campaigns for or against it, belongs to a \
campaign committee or to the initiative committee, issues a voting recommendation, or, \
as an authority (the Federal Council, Parliament, a federal department or office), \
presents or defends the proposal.
- "third_party": it is mentioned, quoted on something other than the proposal, or \
concerned by the topic, without acting in the campaign. For example an expert cited on \
the facts, a company affected by the law, a foreign government, a media outlet cited as \
a source.

Judge each entity from what this article says about it.

Invented examples:
- "Die Partei Beispiel hat an ihrer Delegiertenversammlung die Nein-Parole beschlossen." \
The party: participant.
- "Selon l'économiste Jeanne Roux, la croissance a ralenti l'an dernier." Roux is quoted \
on the facts only: third_party.
- "Bundesrat Hans Exempel verteidigte die Vorlage vor den Medien." Hans Exempel: \
participant.
- "Le comité référendaire estime que l'entreprise Fromagex SA serait touchée par la loi." \
The committee: participant. Fromagex SA: third_party.

Answer with one label for every entity id of the list."""

# --------------------------------------------------------- French lexicon ----
# Added for the French articles only; German keeps mediapos.actors as it is.

TITLES_FR = {
    "président",
    "présidente",
    "conseiller",
    "conseillère",
    "fédéral",
    "fédérale",
    "national",
    "nationale",
    "aux",
    "états",
    "d'état",
    "conseiller fédéral",
    "conseillère fédérale",
    "conseiller national",
    "conseillère nationale",
    "conseiller aux états",
    "conseillère aux états",
    "conseiller d'état",
    "conseillère d'état",
    "ministre",
    "syndic",
    "syndique",
    "maire",
    "député",
    "députée",
    "secrétaire",
    "ambassadeur",
    "ambassadrice",
    "porte-parole",
    "monsieur",
    "madame",
    "m.",
    "mme",
    "me",
    "dr",
    "dr.",
    "prof.",
    "professeur",
    "professeure",
}
ARTICLES_FR = {"le", "la", "les"}  # not "de": it is part of names (de Quervain)
BALLOT_FR = re.compile(r"(initiative|loi|projet|votation|référendum|referendum|objet)$")
ELISION = re.compile(r"^(?:[ldLD]['’])")
GENERIC_ORGS_FR = {
    "parlement",
    "parlement cantonal",
    "grand conseil",
    "conseil d'état",
    "conseil d’état",
    "gouvernement",
    "gouvernement cantonal",
    "conseil communal",
    "conseil municipal",
    "conseil général",
    "conseil administratif",
    "municipalité",
    "exécutif",
    "législatif",
    "police",
    "police cantonale",
    "police municipale",
    "tribunal",
    "tribunal cantonal",
    "cour",
}
GENERIC = GENERIC_ORGS | GENERIC_ORGS_FR


@contextlib.contextmanager
def french_lexicon() -> Iterator[None]:
    """Swap the French lexicon into mediapos.actors for the duration of a call.

    `actors_from_mentions` reads TITLES, ARTICLES, BALLOT and STOP_WORDS from its
    module at call time; the swap is undone on exit, so German calls before and
    after see exactly the German sets.
    """
    names = ("TITLES", "ARTICLES", "BALLOT", "STOP_WORDS")
    saved = {n: getattr(actors_mod, n) for n in names}
    actors_mod.TITLES = TITLES_FR
    actors_mod.ARTICLES = ARTICLES_FR
    actors_mod.BALLOT = BALLOT_FR
    actors_mod.STOP_WORDS = STOP_WORDS_FR
    try:
        yield
    finally:
        for n, v in saved.items():
            setattr(actors_mod, n, v)


def sha(obj: object) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()[:12]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", model.lower()).strip("-")


TAG_SHA = sha([TAG_SYSTEM, TAG_PIECE_WORDS, TAG_RETRIES, TAG_MAX_LOST, TAG_PATCH_DEPTH])
PROMPT_SHAS = {
    "tag": TAG_SHA,
    "link": sha(LINK_SYSTEM),
    "name": sha(NAME_SYSTEM),
    "role": sha(ROLE_SYSTEM),
}

# ------------------------------------------------------------- the models ----


class BudgetExceededError(RuntimeError):
    """A call would take the total spend past the hard cap."""


class Budget:
    """Spend so far (every cached call, all models) plus reservations in flight."""

    def __init__(self, cap: float, spent: float):
        self.cap, self.spent, self.held = cap, spent, 0.0

    def hold(self) -> None:
        if self.spent + self.held + RESERVE_USD > self.cap:
            raise BudgetExceededError(
                f"spent ${self.spent:.4f} + ${self.held:.4f} in flight: "
                f"the next call could pass the ${self.cap:.2f} cap"
            )
        self.held += RESERVE_USD

    def settle(self, cost: float) -> None:
        self.held -= RESERVE_USD
        self.spent += cost


def cache_path(model: str, work: Path = WORK) -> Path:
    return work / f"calls_{slug(model)}.jsonl"


def read_cache(path: Path) -> tuple[list[dict], int]:
    """The rows of one cache file, and how many truncated last lines were dropped.

    A crash in the middle of a write leaves a partial last line; it is dropped
    (that call is simply made again) instead of stopping the load. A bad line
    anywhere else is a real corruption and still raises.
    """
    lines = path.read_text().splitlines() if path.exists() else []
    rows, dropped = [], 0
    for k, line in enumerate(lines):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            if k != len(lines) - 1:
                raise
            dropped += 1
    return rows, dropped


def spent_so_far(work: Path = WORK) -> float:
    total = 0.0
    for path in work.glob("calls_*.jsonl"):
        rows, _ = read_cache(path)
        total += sum(r["cost"] for r in rows)
    return total


@dataclass
class Reply:
    text: str
    finished: bool
    cost: float
    input_tokens: int
    output_tokens: int


class RateLimiter:
    """Spaces request starts at least `60 / rpm` seconds apart, across every
    model that shares it (a per-key limit counts all models together)."""

    def __init__(self, rpm: float):
        self.interval = 60.0 / rpm
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self.lock:
            t = time.monotonic()
            if self.next > t:
                await asyncio.sleep(self.next - t)
            self.next = max(t, self.next) + self.interval

    def pause(self, seconds: float) -> None:
        """Hold every request for `seconds` (a 429 with retry-after)."""
        self.next = max(self.next, time.monotonic() + seconds)


@dataclass(frozen=True)
class Endpoint:
    """An OpenAI-compatible chat endpoint other than OpenRouter.

    No provider routing, no reasoning switch, cost 0 (the API reports none).
    `structured` False sends no `response_format`; the caller then parses the
    first JSON object of the answer. A request still failing after `retries`
    retries raises RuntimeError and is not written to the cache. The answer's
    reasoning text is never stored; its token count is.
    """

    url: str
    key_env: str
    structured: bool = True
    timeout: float = 300.0
    retries: int = 6
    backoff: float = 5.0
    limiter: RateLimiter | None = field(default=None, compare=False)


class Model:
    """One chat model behind a disk cache, a concurrency gate and the budget.

    The cache key is the full request plus the attempt number, so a retry of the
    same request is a new call while a rerun of the script is free.
    """

    def __init__(
        self,
        name: str,
        budget: Budget,
        work: Path = WORK,
        concurrency: int | None = None,
        temperature: float | None = 0,
        endpoint: Endpoint | None = None,
    ):
        """`temperature` None omits the field (models that refuse it).

        `endpoint` None keeps the OpenRouter / Anthropic behaviour unchanged.
        """
        load_dotenv(REPO_ROOT / ".env")
        self.name, self.budget = name, budget
        self.temperature = temperature
        self.endpoint = endpoint
        self.retry_status: collections.Counter = collections.Counter()
        self.gate = asyncio.Semaphore(concurrency or CONCURRENCY[name])
        self.path = cache_path(name, work)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.rows: dict[str, dict] = {}
        loaded, self.truncated = read_cache(self.path)
        if self.truncated:
            # Rewrite without the partial line, so the next append starts clean.
            self.path.write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in loaded)
            )
        for row in loaded:
            self.rows[row["key"]] = row
        self.lock = asyncio.Lock()
        self.calls = 0
        if endpoint is not None:
            self.http = httpx.AsyncClient(
                timeout=httpx.Timeout(endpoint.timeout, connect=30),
                headers={"Authorization": f"Bearer {os.environ[endpoint.key_env]}"},
            )
        elif name == HAIKU:
            self.anthropic = anthropic.AsyncAnthropic()
        else:
            self.http = httpx.AsyncClient(
                timeout=httpx.Timeout(600, connect=30),
                headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"},
            )

    async def close(self) -> None:
        if self.endpoint is None and self.name == HAIKU:
            await self.anthropic.close()
        else:
            await self.http.aclose()

    async def ask(
        self,
        system: str,
        user: str,
        schema: dict | None = None,
        max_tokens: int = 8_000,
        attempt: int = 0,
        key: str | None = None,
    ) -> Reply:
        """`key` replaces the request hash as the cache key (the depiction run's
        spec key); the default keeps the NER behaviour unchanged."""
        k = key or sha([self.name, system, user, schema, max_tokens, attempt])
        if k not in self.rows or self.cut_short(self.rows[k], max_tokens):
            async with self.gate:
                self.budget.hold()
                try:
                    row = await self._call(system, user, schema, max_tokens)
                except BaseException:
                    self.budget.settle(0.0)
                    raise
                self.budget.settle(row["cost"])
            row["key"] = k
            async with self.lock:
                self.rows[k] = row
                self.calls += 1
                with self.path.open("a") as sink:
                    sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                    sink.flush()
        r = self.rows[k]
        return Reply(r["text"], r["finished"], r["cost"], r["input_tokens"], r["output_tokens"])

    def cut_short(self, row: dict, max_tokens: int) -> bool:
        """An endpoint answer cut off by a lower token cap than `max_tokens`.

        It holds no answer, so it is asked again; the new row is appended under
        the same key and wins on reload. Never true outside `endpoint`.
        """
        return (
            self.endpoint is not None
            and row.get("finish_reason") == "length"
            and row.get("output_tokens", 0) < max_tokens
        )

    async def _call(self, system: str, user: str, schema: dict | None, max_tokens: int) -> dict:
        if self.endpoint is not None:
            return await self._endpoint(system, user, schema, max_tokens)
        if self.name == HAIKU:
            return await self._anthropic(system, user, schema, max_tokens)
        return await self._openrouter(system, user, schema, max_tokens)

    async def _anthropic(self, system, user, schema, max_tokens) -> dict:
        config: dict[str, Any] = {"effort": "low"}
        if schema is not None:
            config["format"] = {"type": "json_schema", "schema": schema}
        for attempt in range(8):
            try:
                r = await self.anthropic.messages.create(
                    model=HAIKU,
                    max_tokens=max_tokens,
                    thinking={"type": "disabled"},
                    output_config=config,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                )
                break
            except anthropic.APIStatusError as e:
                if e.status_code not in (429, 500, 502, 503, 529) or attempt == 7:
                    raise
            except anthropic.APIConnectionError:
                if attempt == 7:
                    raise
            await asyncio.sleep(min(120, 5 * 2**attempt))
        text = next((b.text for b in r.content if b.type == "text"), "")
        cost = (r.usage.input_tokens * HAIKU_PRICE[0] + r.usage.output_tokens * HAIKU_PRICE[1]) / 1e6
        return {
            "model": HAIKU,
            "provider": "anthropic",
            "text": text,
            "finished": r.stop_reason == "end_turn",
            "cost": cost,
            "input_tokens": r.usage.input_tokens,
            "output_tokens": r.usage.output_tokens,
        }

    async def _openrouter(self, system, user, schema, max_tokens) -> dict:
        body: dict[str, Any] = {
            "model": self.name,
            "provider": OPENROUTER_PROVIDER,
            "reasoning": {"enabled": False},
            "usage": {"include": True},
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        for attempt in range(10):
            try:
                resp = await self.http.post(OPENROUTER_URL, json=body)
                data = resp.json() if resp.content else {}
            except (httpx.TransportError, json.JSONDecodeError):
                data, resp = {}, None
            ok = (
                resp is not None
                and resp.status_code == 200
                and "error" not in data
                and data.get("choices")
                and "usage" in data
            )
            if ok:
                break
            status = resp.status_code if resp is not None else None
            if status in (400, 401, 402, 403) and attempt >= 2:
                raise RuntimeError(f"OpenRouter refused the request: HTTP {status}")
            if attempt == 9:
                raise RuntimeError(f"OpenRouter kept failing: HTTP {status}")
            await asyncio.sleep(min(120, 3 * 2**attempt))
        choice = data["choices"][0]
        return {
            "model": self.name,
            "served_model": data.get("model"),
            "provider": data.get("provider"),
            "text": choice["message"].get("content") or "",
            "finished": choice.get("finish_reason") == "stop",
            "cost": float(data["usage"].get("cost") or 0.0),
            "input_tokens": data["usage"].get("prompt_tokens", 0),
            "output_tokens": data["usage"].get("completion_tokens", 0),
        }


    async def _endpoint(self, system, user, schema, max_tokens) -> dict:
        ep = self.endpoint
        body: dict[str, Any] = {
            "model": self.name,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if schema is not None and ep.structured:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "answer", "strict": True, "schema": schema},
            }
        for attempt in range(ep.retries + 1):
            if ep.limiter is not None:
                await ep.limiter.wait()
            t0 = time.monotonic()
            status: int | str | None = None
            retry_after = 0.0
            try:
                resp = await self.http.post(ep.url, json=body)
                status = resp.status_code
                with contextlib.suppress(ValueError):
                    retry_after = float(resp.headers.get("retry-after", 0) or 0)
                data = resp.json() if resp.content else {}
            except httpx.TimeoutException:
                status, data = "timeout", {}
            except (httpx.TransportError, json.JSONDecodeError):
                status, data = "network", {}
            latency = time.monotonic() - t0
            if status == 200 and isinstance(data, dict) and data.get("choices"):
                break
            retryable = status in ("timeout", "network") or (
                isinstance(status, int) and (status == 429 or status >= 500)
            )
            if status == 200:
                retryable = True  # a 200 without choices: treat as a server fault
            self.retry_status[str(status)] += 1
            if not retryable:
                raise RuntimeError(f"endpoint refused the request: HTTP {status}")
            if attempt == ep.retries:
                raise RuntimeError(f"endpoint kept failing: {status}")
            if status == 429 and ep.limiter is not None:
                ep.limiter.pause(retry_after + 1)
            await asyncio.sleep(max(retry_after, min(300, ep.backoff * 2**attempt)))
        choice = data["choices"][0]
        usage = data.get("usage") or {}
        details = usage.get("completion_tokens_details") or {}
        return {
            "model": self.name,
            "served_model": data.get("model"),
            "provider": "endpoint",
            "text": choice["message"].get("content") or "",
            "finished": choice.get("finish_reason") == "stop",
            "finish_reason": choice.get("finish_reason"),
            "cost": 0.0,
            "input_tokens": usage.get("prompt_tokens", 0),
            "output_tokens": usage.get("completion_tokens", 0),
            "reasoning_tokens": details.get("reasoning_tokens") or 0,
            "latency_s": round(latency, 3),
            "structured": schema is not None and ep.structured,
        }


def parse_json(reply: Reply) -> dict | None:
    if not reply.finished:
        return None
    text = reply.text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        out = json.loads(text)
    except json.JSONDecodeError:
        return None
    return out if isinstance(out, dict) else None


# ---------------------------------------------------------------- tagging ----

STATS = ["calls", "dropped_tags", "patched_chars", "missing_chars", "responses",
         "wellformed_responses", "cost"]  # fmt: skip


def wellformed(text: str) -> bool:
    """Every tag opens and closes, none is nested, no stray tag markup is left."""
    if any("<" in m.group(2) for m in TAG.finditer(text)):
        return False
    return not re.search(r"</?e\b", TAG.sub("", text))


async def tag_piece(model: Model, piece: str, names: dict[str, str], depth: int = 0):
    """`mediapos.ner.tag_piece` with the bilingual prompt and any model.

    Same logic: up to 1 + TAG_RETRIES copies, the one losing least is kept,
    passages it skipped are tagged again on their own (depth TAG_PATCH_DEPTH).
    Returns spans, counters, the first response's well-formedness and an error.
    """
    used = dict.fromkeys(STATS, 0)
    used["cost"] = 0.0
    first_ok = None
    best, best_lost = None, 0
    user = f"Entities already found in this article:\n{table_lines(names)}\n\nPiece:\n{piece}"
    for attempt in range(1 + TAG_RETRIES):
        reply = await model.ask(TAG_SYSTEM, user, attempt=attempt)
        used["calls"] += 1
        used["cost"] += reply.cost
        used["responses"] += 1
        ok = reply.finished and wellformed(reply.text)
        used["wellformed_responses"] += ok
        if first_ok is None:
            first_ok = ok
        if not reply.finished:
            continue
        attempt_result = align(piece, *untag(reply.text))
        lost = sum(z - a for a, z in attempt_result[2])
        if best is None or lost < best_lost:
            best, best_lost = attempt_result, lost
        if lost <= TAG_MAX_LOST * len(piece):
            break
    if best is None:
        return [], used, first_ok, "no finished answer for the piece"
    spans, dropped, gaps = best
    used["dropped_tags"] += dropped
    if depth == TAG_PATCH_DEPTH:
        used["missing_chars"] += sum(z - a for a, z in gaps)
        return spans, used, first_ok, None
    local = dict(names)
    update_names(local, piece, spans)
    for a, z in gaps:
        sub, sub_used, _, error = await tag_piece(model, piece[a:z], local, depth + 1)
        for k in sub_used:
            used[k] += sub_used[k]
        if error:
            return [], used, first_ok, error
        spans = [x for x in spans if x[1] <= a or x[0] >= z] + [
            (a + s, a + e, i) for s, e, i in sub
        ]
        used["patched_chars"] += z - a
    return sorted(spans), used, first_ok, None


async def tag_article(model: Model, article_id: str, text: str) -> dict:
    """`mediapos.ner.tag_article`: piece by piece, the name table carried forward."""
    names: dict[str, str] = {}
    mentions = []
    used = dict.fromkeys(STATS, 0)
    used["cost"] = 0.0
    pieces = chunks(text, TAG_PIECE_WORDS)
    first_ok = []
    for start, end in pieces:
        spans, piece_used, ok, error = await tag_piece(model, text[start:end], names)
        for k in piece_used:
            used[k] += piece_used[k]
        first_ok.append(bool(ok))
        if error:
            return {"id": article_id, "model": model.name, "sha": TAG_SHA, "error": error,
                    "pieces": len(pieces), "first_wellformed": first_ok, **used}  # fmt: skip
        spans = [(start + s, start + e, eid) for s, e, eid in spans]
        update_names(names, text, spans)
        mentions += spans
    return {
        "id": article_id,
        "model": model.name,
        "sha": TAG_SHA,
        "chars": len(text),
        "pieces": len(pieces),
        "first_wellformed": first_ok,
        "entities": names,
        "mentions": mentions,
        **used,
    }


def tags_path(model: str) -> Path:
    return WORK / f"tags_{slug(model)}.jsonl"


def tag_results(model: str) -> dict[str, dict]:
    path = tags_path(model)
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text().splitlines())
    return {r["id"]: r for r in rows if r["sha"] == TAG_SHA}


class Progress:
    """Counts and an ETA to the log, no text."""

    def __init__(self, label: str, total: int, budget: Budget, every: float = 30.0):
        self.label, self.total, self.budget, self.every = label, total, budget, every
        self.done, self.t0, self.last = 0, time.monotonic(), 0.0

    def tick(self, n: int = 1) -> None:
        self.done += n
        now = time.monotonic()
        if now - self.last >= self.every or self.done == self.total:
            self.last = now
            el = now - self.t0
            eta = el / self.done * (self.total - self.done) if self.done else float("nan")
            print(f"[{self.label}] {self.done}/{self.total} "
                  f"elapsed {el / 60:.1f} min, eta {eta / 60:.1f} min, "
                  f"spent ${self.budget.spent:.3f}", flush=True)  # fmt: skip


async def tag_all(model: Model, frame: pd.DataFrame, progress: Progress) -> None:
    """Tag what the cache lacks; rows are appended as each article finishes."""
    done = tag_results(model.name)
    todo = frame[[i not in done or "error" in done[i] for i in frame["id"]]]
    progress.tick(len(frame) - len(todo))
    path = tags_path(model.name)

    async def one(article_id: str, text: str, sink) -> None:
        row = await tag_article(model, article_id, text)
        sink.write(json.dumps(row, ensure_ascii=False) + "\n")
        sink.flush()
        progress.tick()

    with path.open("a") as sink:
        async with asyncio.TaskGroup() as tg:
            for i, t in zip(todo["id"], todo["text"], strict=True):
                tg.create_task(one(i, t, sink))


def tag_mentions(frame: pd.DataFrame, tagged: dict[str, dict], model: str) -> pd.DataFrame:
    """Tags and filled-in repeats as mention rows (columns as in mediapos.ner)."""
    rows = []
    for i, text, lang in zip(frame["id"], frame["text"], frame["language"], strict=True):
        spans = [tuple(x) for x in tagged[i]["mentions"]]
        found = [(s, e, eid, False) for s, e, eid in spans]
        found += [(s, e, eid, True) for s, e, eid in fill_repeats(text, spans)]
        for s, e, eid, filled in found:
            kind = "person" if eid[0] == "P" else "organization"
            rows.append((i, lang, model, s, e, text[s:e], kind, eid, filled))
    return pd.DataFrame(
        rows,
        columns=["id", "language", "model", "start", "end", "mention", "type", "entity", "filled"],
    )


# ----------------------------------------------------------------- actors ----


def actors_bilingual(mentions: pd.DataFrame) -> pd.DataFrame:
    """`actors_from_mentions` per language; French with the French lexicon.

    The French mention is cleaned of a leading elided article (l'UDC -> UDC)
    first; the surface string is kept in `surface`.
    """
    out = []
    for lang, m in mentions.groupby("language"):
        m = m.copy()
        m["surface"] = m["mention"]
        if lang == "fr":
            m["mention"] = m["mention"].str.replace(ELISION, "", regex=True)
            m = m[m["mention"].str.strip() != ""]
            with french_lexicon():
                out.append(actors_from_mentions(m))
        else:
            out.append(actors_from_mentions(m))
    return pd.concat(out, ignore_index=True)


def is_generic(actor: pd.Series) -> pd.Series:
    return (actor.str[0] == "O") & actor.str[2:].isin(GENERIC)


# ---------------------------------------------------------------- linking ----


class BilingualWikidata(WikidataCache):
    """The A-631 cache, searching in German or French and reading de/fr labels.

    Requests stay serial (as Wikidata asks), at most one per WIKIDATA_PACE seconds.
    """

    def __init__(self, path: Path = WIKIDATA_CACHE):
        super().__init__(path, fetch=lambda params: self._fetch(params, pace=self.pace))
        load_dotenv(REPO_ROOT / ".env")
        contact = os.environ.get("WIKIDATA_CONTACT", "").strip()
        # Wikimedia counts a client without contact details in its User-Agent as
        # unidentified (10 requests a minute); with one, 200 a minute. The contact
        # is read from .env and never written to a file.
        self.pace = WIKIDATA_PACE if contact else 6.5
        self.session = requests.Session()
        self.session.headers["User-Agent"] = (
            f"{USER_AGENT.split(' (')[0]} ({contact}; ETH Zurich research) "
            f"python-requests/{requests.__version__}"
            if contact
            else USER_AGENT
        )
        self.last = 0.0

    def search(self, name: str, limit: int = 7, language: str = "de") -> list[str]:
        answer = self.get(
            {
                "action": "wbsearchentities",
                "search": name,
                "language": language,
                "uselang": language,
                "type": "item",
                "limit": limit,
            }
        )
        return [c["id"] for c in answer.get("search", [])]

    def entities(self, qids: list[str]) -> dict[str, dict]:
        out = {}
        qids = sorted(set(qids))
        for k in range(0, len(qids), 50):
            answer = self.get(
                {
                    "action": "wbgetentities",
                    "ids": "|".join(qids[k : k + 50]),
                    "props": "labels|descriptions|claims",
                    "languages": "de|fr|en",
                }
            )
            out.update(answer.get("entities", {}))
        return out


def bilingual_summary(qid: str, entity: dict) -> dict:
    """`linking.summarize`, plus French labels and 'suisse' in a French description."""
    s = summarize(qid, entity)
    fr_desc = entity.get("descriptions", {}).get("fr", {}).get("value", "")
    s["swiss"] = s["swiss"] or bool(re.search(r"suisse", fr_desc, re.IGNORECASE))
    labels = entity.get("labels", {})
    s["label_de"] = labels.get("de", {}).get("value")
    s["label_fr"] = labels.get("fr", {}).get("value")
    s["label_en"] = labels.get("en", {}).get("value")
    s["description_fr"] = fr_desc
    s["party_qids"] = current_parties(entity)
    return s


def current_parties(entity: dict) -> list[str]:
    """P102 values without an end date (P582); all of them if every one has one."""
    claims = entity.get("claims", {}).get("P102", [])
    ids, open_ids = [], []
    for c in claims:
        value = c["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
        if not value:
            continue
        ids.append(value)
        if "P582" not in c.get("qualifiers", {}):
            open_ids.append(value)
    return sorted(set(open_ids or ids))


def search_all(wd: BilingualWikidata, spellings: dict[str, list[str]],
               languages: dict[str, list[str]], progress: Progress,
               limit: int = 12) -> dict[str, list[str]]:  # fmt: skip
    """`linking.search_candidates`, in every language the actor appears in."""
    out = {}
    for actor, forms in spellings.items():
        longest = max(forms, key=lambda f: (len(f.split()), len(f)))
        queries = dict.fromkeys(q.casefold() for q in (actor[2:], forms[0], longest))
        found: list[str] = []
        for lang in languages[actor]:
            for q in queries:
                found += [x for x in wd.search(q, language=lang) if x not in found]
        out[actor] = found[:limit]
        progress.tick()
    return out


def candidate_lines(candidates: list[dict], class_label: dict[str, str]) -> str:
    return "\n".join(
        f"- {c['qid']}: {c['label'] or c['label_fr'] or c['label_en'] or '?'} — "
        f"{c['description'] or c['description_fr'] or 'no description'} "
        f"(instance of: {', '.join(class_label.get(x, x) for x in c['classes'][:3]) or '?'})"
        for c in candidates
    )


async def decide(found, linkable, spellings, texts, summary, class_label, model):
    """actor -> (qid, method): the rule when it is sure, the model otherwise."""
    picks, jobs = {}, []
    for actor, qids in found.items():
        kind = "person" if actor[0] == "P" else "organization"
        cands = [summary[q] for q in qids if q in summary and not summary[q]["class"]]
        picks[actor] = rule_pick(kind, cands)
        if picks[actor][1] != "ambiguous":
            continue
        sentences = "\n".join(
            f"- {s}" for s in contexts(linkable.get_group(actor), texts, 1, 3)
        )
        user = (f"Name: {spellings[actor][0]} ({kind})\n"
                f"Written as: {', '.join(spellings[actor][:6])}\n"
                f"Sentences:\n{sentences}\nCandidates:\n{candidate_lines(cands, class_label)}")  # fmt: skip
        schema = {
            "type": "object",
            "required": ["qid"],
            "additionalProperties": False,
            "properties": {"qid": {"type": "string", "enum": [c["qid"] for c in cands] + ["none"]}},
        }
        jobs.append((actor, user, schema, {c["qid"] for c in cands}))
    replies = await asyncio.gather(
        *(model.ask(LINK_SYSTEM, u, schema=s, max_tokens=200) for _, u, s, _ in jobs)
    )
    for (actor, _, _, allowed), reply in zip(jobs, replies, strict=True):
        qid = (parse_json(reply) or {}).get("qid", "none")
        if qid in allowed:
            picks[actor] = (qid, "model")
        else:
            picks[actor] = (None, "model: none" if qid == "none" else "model: invalid")
    return picks


async def official_names(actors, linkable, spellings, texts, model) -> dict[str, str]:
    schema = {
        "type": "object",
        "required": ["name"],
        "additionalProperties": False,
        "properties": {"name": {"type": "string"}},
    }
    jobs = []
    for actor in actors:
        kind = "person" if actor[0] == "P" else "organization"
        sentences = "\n".join(
            f"- {s}" for s in contexts(linkable.get_group(actor), texts, 1, 3)
        )
        jobs.append((actor, f"Name: {spellings[actor][0]} ({kind})\n"
                            f"Written as: {', '.join(spellings[actor][:6])}\n"
                            f"Sentences:\n{sentences}"))  # fmt: skip
    replies = await asyncio.gather(
        *(model.ask(NAME_SYSTEM, u, schema=schema, max_tokens=200) for _, u in jobs)
    )
    names = {a: str((parse_json(r) or {}).get("name", "unknown")).strip()
             for (a, _), r in zip(jobs, replies, strict=True)}  # fmt: skip
    return {a: n for a, n in names.items() if n and n.lower() != "unknown"}


async def link(actor_mentions: pd.DataFrame, texts: dict[str, str], wd: BilingualWikidata,
               model: Model, budget: Budget) -> tuple[pd.DataFrame, dict]:  # fmt: skip
    """`linking.link_actors` in two languages: one row per actor and the candidate summaries.

    Generic organizations (GENERIC, German and French) are not linked. Every other
    actor is searched in each language it appears in; the rule decides when it is
    sure, the model otherwise; an actor left without a QID is renamed by the model
    (official name), searched again under that name, and decided again.
    """
    m = actor_mentions
    linkable_rows = m[~is_generic(m["actor"])]
    linkable = linkable_rows.groupby("actor")
    spellings = {a: g["mention"].value_counts().index.tolist() for a, g in linkable}
    languages = {a: sorted(g["language"].unique(), key=["de", "fr"].index) for a, g in linkable}
    found = search_all(wd, spellings, languages, Progress("search", len(spellings), budget))

    def describe(qids: set[str]) -> tuple[dict, dict]:
        entities = wd.entities(sorted(qids))
        summary = {q: bilingual_summary(q, e) for q, e in entities.items() if "missing" not in e}
        class_ids = sorted({c for x in summary.values() for c in x["classes"]})
        class_label = {}
        for q, e in wd.entities(class_ids).items():
            labels = e.get("labels", {})
            class_label[q] = (labels.get("de") or labels.get("fr") or labels.get("en") or {}).get("value", q)
        return summary, class_label

    summary, class_label = describe({q for qs in found.values() for q in qs})
    print(f"[link] {len(found)} actors searched, {len(summary)} candidates", flush=True)
    picks = await decide(found, linkable, spellings, texts, summary, class_label, model)
    missed = [a for a, (q, _) in picks.items() if q is None]
    print(f"[link] first pass: {len(missed)} actors without a QID; renaming", flush=True)
    renamed = await official_names(missed, linkable, spellings, texts, model)
    again = {}
    for a, n in renamed.items():
        extra = []
        for lang in languages[a]:
            extra += [x for x in wd.search(n, language=lang) if x not in extra]
        again[a] = list(dict.fromkeys(extra + found[a]))[:12]
    s2, c2 = describe({q for qs in again.values() for q in qs})
    summary.update(s2)
    class_label.update(c2)
    for a, (q, how) in (await decide(again, linkable, spellings, texts, summary, class_label, model)).items():
        picks[a] = (q, f"renamed, {how}")
    # 'place' is the rule's way of saying an organization's best match is a place:
    # a place is never an organization here (spec), so it gets no QID.
    links = pd.DataFrame(
        [{"actor": a, "qid": (q if how not in ("place", "renamed, place") else None),
          "method": how, "official_name": renamed.get(a)} for a, (q, how) in picks.items()]  # fmt: skip
    )
    generic = pd.DataFrame({"actor": m.loc[is_generic(m["actor"]), "actor"].unique(), "method": "generic"})
    return pd.concat([links, generic], ignore_index=True), summary


def merge_entities(actor_mentions: pd.DataFrame, links: pd.DataFrame) -> pd.DataFrame:
    """Mentions with `qid` and `entity` (the QID, or the actor key when unlinked)."""
    linked = actor_mentions.rename(columns={"entity": "local_id"}).merge(
        links[["actor", "qid", "method"]], on="actor", how="left"
    )
    linked["entity"] = linked["qid"].fillna(linked["actor"])
    return linked


# ------------------------------------------------------------------ roles ----


def role_inputs(linked: pd.DataFrame, summary: dict) -> dict[str, list[tuple[str, str, str]]]:
    """article -> [(entity, name shown, type)], entities in order of first mention."""
    out: dict[str, list] = {}
    for article_id, g in linked.sort_values(["id", "start"]).groupby("id", sort=False):
        items = []
        for entity, h in g.groupby("entity", sort=False):
            shown = h["surface"].value_counts().index[0]
            qid = h["qid"].iloc[0]
            if isinstance(qid, str) and qid in summary:
                s = summary[qid]
                label = s["label_de"] if h["language"].iloc[0] == "de" else s["label_fr"]
                label = label or s["label_en"] or s["label"]
                if label and key(label) != key(shown):
                    shown = f"{shown} (Wikidata: {label})"
            kind = "person" if h["actor"].iloc[0][0] == "P" else "organization"
            items.append((entity, shown, kind))
        out[article_id] = items
    return out


def role_request(proposal: str, day: str, items: list[tuple[str, str, str]], text: str):
    ids = [f"E{k + 1}" for k in range(len(items))]
    lines = "\n".join(f"{i} = {shown} ({kind})" for i, (_, shown, kind) in zip(ids, items, strict=True))
    user = (f"Proposal: {proposal} (federal vote of {day})\n\n"
            f"Entities:\n{lines}\n\nArticle:\n{text}")  # fmt: skip
    schema = {
        "type": "object",
        "required": ids,
        "additionalProperties": False,
        "properties": {i: {"type": "string", "enum": ["participant", "third_party"]} for i in ids},
    }
    return ids, user, schema


async def roles(model: Model, inputs: dict, articles: pd.DataFrame, texts: dict[str, str],
                progress: Progress) -> pd.DataFrame:  # fmt: skip
    """One call per article: a label per entity of its list. Unanswered ids stay NaN."""
    meta = articles.set_index("id")

    async def one(article_id: str) -> list[tuple]:
        items = inputs.get(article_id, [])
        if not items:
            progress.tick()
            return []
        a = meta.loc[article_id]
        proposal = a["title_de"] if a["language"] == "de" else a["title_fr"]
        ids, user, schema = role_request(proposal, a["voting_day"], items, texts[article_id])
        reply = await model.ask(ROLE_SYSTEM, user, schema=schema,
                                max_tokens=max(400, 20 * len(ids) + 200))  # fmt: skip
        answer = parse_json(reply) or {}
        progress.tick()
        return [(article_id, entity, answer.get(i) if answer.get(i) in ("participant", "third_party") else None)
                for i, (entity, _, _) in zip(ids, items, strict=True)]  # fmt: skip

    results = await asyncio.gather(*(one(i) for i in articles["id"]))
    return pd.DataFrame([r for rs in results for r in rs], columns=["id", "entity", "role"])


# ------------------------------------------------------------------ gate ----


def entity_sets(mentions: pd.DataFrame) -> dict[str, set[str]]:
    """Per article, the normalised strings of the tagged mentions (both types)."""
    tags = mentions[~mentions["filled"]]
    return {i: {key(x) for x in g["mention"]} - {""} for i, g in tags.groupby("id")}


def set_f1(cand: dict[str, set], ref: dict[str, set], ids: list[str]) -> dict:
    """Micro F1 of the candidate's sets against the reference's, over `ids`."""
    tp = fp = fn = 0
    for i in ids:
        c, r = cand.get(i, set()), ref.get(i, set())
        tp, fp, fn = tp + len(c & r), fp + len(c - r), fn + len(r - c)
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision_vs_ref": p, "recall_vs_ref": r, "f1": f1, "tp": tp, "fp": fp, "fn": fn}


def cohen_kappa(a: list[str], b: list[str]) -> float:
    n = len(a)
    if n == 0:
        return float("nan")
    labels = sorted(set(a) | set(b))
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = collections.Counter(a), collections.Counter(b)
    pe = sum(ca[x] * cb[x] for x in labels) / n**2
    return 1.0 if pe == 1 else (po - pe) / (1 - pe)


def tag_quality(results: list[dict]) -> dict:
    pieces = sum(r["pieces"] for r in results)
    first_ok = sum(sum(r["first_wellformed"]) for r in results)
    chars = sum(r["chars"] for r in results if "chars" in r)
    return {
        "articles": len(results),
        "articles_failed": sum("error" in r for r in results),
        "pieces": pieces,
        "pieces_wellformed_first_response": first_ok,
        "share_pieces_wellformed": first_ok / pieces if pieces else float("nan"),
        "responses": sum(r["responses"] for r in results),
        "responses_wellformed": sum(r["wellformed_responses"] for r in results),
        "chars": chars,
        "missing_chars": sum(r["missing_chars"] for r in results),
        "share_chars_lost": sum(r["missing_chars"] for r in results) / chars if chars else float("nan"),
        "patched_chars": sum(r["patched_chars"] for r in results),
        "dropped_tags": sum(r["dropped_tags"] for r in results),
        "cost_usd": sum(r["cost"] for r in results),
    }


def nan_to_none(obj: Any) -> Any:
    if isinstance(obj, float) and np.isnan(obj):
        return None
    if isinstance(obj, dict):
        return {k: nan_to_none(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [nan_to_none(v) for v in obj]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.floating):
        return None if np.isnan(obj) else float(obj)
    return obj
