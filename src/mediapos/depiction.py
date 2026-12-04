"""How an article depicts one actor, item by item, name masked: the pure part.

Masking, `leak_count`, the prompt, the response schema, call validation, the
item mapping and the per-pair aggregation of `docs/depiction_spec.md` (§ 3).
Nothing here does I/O except reading the codebook file; the network, the
files and the database live in `scripts/23_depiction.py`.

The aggregation here is the reference implementation of the `depiction_pairs`
view (`supabase/migrations/*_depiction.sql`); both follow the same rules and
the store phase compares them.

Reused from `mediapos.tone_llm` where the behaviour is the same: span merging,
the quote check (whitespace collapsed, soft hyphen ignored), the JSON parsing
and the call key.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from .config import REPO_ROOT
from .tone_llm import call_key, merge_spans, parse_content, quote_found, sha256

__all__ = ["call_key", "quote_found", "sha256"]

CODEBOOK_PATH = REPO_ROOT / "docs" / "depiction_codebook.md"
CODEBOOK_START = "## The task"

# Slot -> OpenRouter model. `temperature` None means "omit it" (the stand-in).
MODELS: dict[str, dict] = {
    "deepseek": {
        "id": "deepseek/deepseek-v4.1-flash-1017",
        "temperature": 0,
        "concurrency": 32,
    },
    "mistral": {
        "id": "mistralai/mistral-small-2603",
        "temperature": 0,
        "concurrency": 16,
    },
    "gemini": {
        "id": "google/gemini-3.1-flash-lite",
        "temperature": 0,
        "concurrency": 32,
    },
}
STANDIN = {"luna": {"id": "openai/gpt-6-luna", "temperature": None, "concurrency": 16}}
MAX_TOKENS = 700
CONDITIONS = ("masked", "unmasked")

# Byte-exact: its sha256 is `prompt_sha`, part of every cache key (spec § 3.3).
USER_TEMPLATE = """Proposal: {proposal_title}
Target: {target}
Type: {kind}
{spellings_line}

Article:
{text}"""
PROMPT_SHA = sha256(USER_TEMPLATE)

MASKS = {
    ("person", "de"): "Person A",
    ("person", "fr"): "Personne A",
    ("organization", "de"): "Organisation A",
    ("organization", "fr"): "Organisation A",
}

# --------------------------------------------------------------- the items ----

PROMINENCE = ("headline", "central", "secondary", "passing")
VOICE = ("interview", "quoted", "none")
SIGNED = ("-1", "0", "1", "none")
OTHERS = ("criticism", "praise", "both", "none")
OUTCOME = ("failure", "success", "mixed", "none")
POSITION = ("yes", "no", "mixed", "unstated")
OVERALL = ("-2", "-1", "0", "1", "2", "n/a")
NA = "n/a"

# Items with a value and a quote, in codebook order.
QUOTED_ITEMS: dict[str, tuple[str, ...]] = {
    "journalist": SIGNED,
    "others": OTHERS,
    "outcome": OUTCOME,
    "competence": SIGNED,
    "integrity": SIGNED,
    "headline_frame": SIGNED,
    "position": POSITION,
}
# The items that enter `index` (spec § 3.6); `position` never does.
INDEX_ITEMS = (
    "journalist",
    "others",
    "outcome",
    "competence",
    "integrity",
    "headline_frame",
)
# Every categorical answer of a call, for majorities and agreement.
ALL_ITEMS = ("prominence", "voice", *QUOTED_ITEMS, "overall")
# A value that needs no quote (codebook, Output).
NO_QUOTE = {"none", "0", "unstated"}


def _item(values: tuple[str, ...], rebuttal: bool = False) -> dict:
    props: dict = {"value": {"type": "string", "enum": list(values)}}
    if rebuttal:
        props["rebuttal"] = {"type": "boolean"}
    props["quote"] = {"type": "string"}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


# Every value is a string, `overall` included ("-2" … "2", "n/a"): one type per
# field keeps strict structured output portable across the three providers.
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "prominence": {"type": "string", "enum": list(PROMINENCE)},
        "voice": {"type": "string", "enum": list(VOICE)},
        "journalist": _item(SIGNED),
        "others": _item(OTHERS, rebuttal=True),
        "outcome": _item(OUTCOME),
        "competence": _item(SIGNED),
        "integrity": _item(SIGNED),
        "headline_frame": _item(SIGNED),
        "position": _item(POSITION),
        "overall": {"type": "string", "enum": list(OVERALL)},
    },
    "required": list(ALL_ITEMS),
    "additionalProperties": False,
}


def codebook_text(path: Path = CODEBOOK_PATH) -> str:
    """The system prompt: the codebook from `## The task` to the end, verbatim."""
    full = path.read_text(encoding="utf-8")
    return full[full.index(CODEBOOK_START) :]


# ---------------------------------------------------------------- masking ----

ELIDED = re.compile(r"^[lLdD]['’]")


def mask_text(text: str, spans: list[tuple[int, int]], replacement: str) -> str:
    """Replace every span, merged first, last to first so offsets hold.

    A French elided article at the start of a span stays in the text:
    `l'UDC` becomes `l'Organisation A`.
    """
    for s, e in reversed(merge_spans(spans)):
        if ELIDED.match(text[s:e]) and e - s > 2:
            s += 2
        text = text[:s] + replacement + text[e:]
    return text


ABBREVIATION = re.compile(r"^[A-ZÄÖÜÉÈ]{2,}$")


def leak_terms(
    spellings: list[str], kind: str, labels: list[str], is_party: bool
) -> tuple[list[str], list[str]]:
    """The strings whose presence after masking counts as a leak (spec § 3.4).

    Returns (terms, abbreviations): terms count on word boundaries; an
    abbreviation (two or more capitals) counts only when followed by `-`, as
    the first part of a compound (`SVP-Nationalrat`).

    - every spelling of three or more characters;
    - for a person, the surname (last word of each Wikidata label);
    - for a party, its Wikidata labels in German and French.
    """
    terms = {s for s in spellings if len(s) >= 3}
    for label in labels:
        if not label:
            continue
        if kind == "person":
            surname = label.split()[-1]
            if len(surname) >= 3:
                terms.add(surname)
        elif is_party and len(label) >= 3:
            terms.add(label)
    abbreviations = {s for s in spellings if ABBREVIATION.match(s)}
    order = lambda t: (-len(t), t)  # noqa: E731
    return sorted(terms, key=order), sorted(abbreviations, key=order)


def leak_count(masked: str, terms: list[str], abbreviations: list[str] = ()) -> int:
    """Non-overlapping occurrences, case-sensitive, longest alternative first."""
    alts = [rf"(?<!\w){re.escape(t)}(?!\w)" for t in terms]
    alts += [rf"(?<!\w){re.escape(a)}(?=-)" for a in abbreviations]
    if not alts:
        return 0
    return len(re.findall("|".join(alts), masked))


# ---------------------------------------------------------------- prompts ----


@dataclass(frozen=True)
class Pair:
    article_id: str
    entity: str  # the NER key (a QID or 'O:…' / 'P:…')
    entity_id: str  # the stored id (a QID or 'x:<hash>')
    kind: str  # person | organization
    language: str  # de | fr
    spans: tuple[tuple[int, int], ...]
    spellings: tuple[str, ...]  # distinct spellings, most frequent first
    labels: tuple[str, ...] = field(default=())  # Wikidata labels, de and fr
    is_party: bool = False


def spellings_by_frequency(mentions: list[tuple[int, str]]) -> list[str]:
    """Distinct mention strings, most frequent first, ties by first occurrence."""
    counts = Counter(m for _, m in mentions)
    first: dict[str, int] = {}
    for start, m in sorted(mentions):
        first.setdefault(m, start)
    return sorted(counts, key=lambda m: (-counts[m], first[m]))


def build_user_prompt(
    text: str, pair: Pair, condition: str, proposal_title: str
) -> tuple[str, int | None]:
    """The user message and, for `masked`, its `leak_count`."""
    if condition == "unmasked":
        target, *others = pair.spellings
        line = f"Also referred to as: {', '.join(others)}" if others else ""
        prompt = USER_TEMPLATE.format(
            proposal_title=proposal_title,
            target=target,
            kind=pair.kind,
            spellings_line=line,
            text=text,
        )
        return prompt, None
    if condition != "masked":
        raise ValueError(condition)
    mask = MASKS[(pair.kind, pair.language)]
    masked = mask_text(text, list(pair.spans), mask)
    terms, abbr = leak_terms(
        list(pair.spellings), pair.kind, list(pair.labels), pair.is_party
    )
    prompt = USER_TEMPLATE.format(
        proposal_title=proposal_title,
        target=mask,
        kind=pair.kind,
        spellings_line="",
        text=masked,
    )
    return prompt, leak_count(masked, terms, abbr)


def article_of_prompt(prompt: str) -> str:
    """The article text inside a user prompt: what quotes are checked against."""
    return prompt.split("\n\nArticle:\n", 1)[1]


# ------------------------------------------------------------- validation ----


@dataclass
class Parsed:
    """One call after § 3.5. `values` holds every item; a voided item is None."""

    values: dict[str, str | None]
    rebuttal: bool | None
    voided: dict[str, str]  # item -> "missing" | "not_found"
    error: str | None
    passing_violations: int = 0  # items 3-7 not `none` under `passing` (reported only)

    @property
    def valid(self) -> bool:
        return self.error is None


def _invalid(error: str) -> Parsed:
    return Parsed({k: None for k in ALL_ITEMS}, None, {}, error[:200])


def _overall(raw: object) -> str | None:
    """`overall` as a string of its closed list; an integer -2..2 is accepted."""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and -2 <= raw <= 2:
        return str(raw)
    if isinstance(raw, str) and raw.strip() in OVERALL:
        return raw.strip()
    return None


def validate(content: str | None, sent_text: str) -> Parsed:
    """Spec § 3.5 for one response.

    Invalid (the whole call): unparsable, a missing field, a value outside its
    closed list, or `overall` = "n/a" not exactly when `prominence` = passing.
    Voided (the item only): a non-empty value without a quote, or a quote not
    found verbatim in the text sent.
    """
    try:
        obj = parse_content(content)
    except (ValueError, TypeError) as e:
        return _invalid(f"unparsable: {e}")

    values: dict[str, str | None] = {}
    for name, allowed in (("prominence", PROMINENCE), ("voice", VOICE)):
        v = obj.get(name)
        if v not in allowed:
            return _invalid(f"{name}: {v!r}")
        values[name] = v
    quotes: dict[str, str] = {}
    rebuttal = None
    for name, allowed in QUOTED_ITEMS.items():
        item = obj.get(name)
        if not isinstance(item, dict):
            return _invalid(f"{name}: not an object")
        v, q = item.get("value"), item.get("quote", "")
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        if v not in allowed:
            return _invalid(f"{name}: {v!r}")
        if q is None:
            q = ""
        if not isinstance(q, str):
            return _invalid(f"{name}: quote not a string")
        if name == "others":
            rebuttal = item.get("rebuttal")
            if not isinstance(rebuttal, bool):
                return _invalid(f"others.rebuttal: {rebuttal!r}")
        values[name], quotes[name] = v, q
    overall = _overall(obj.get("overall"))
    if overall is None:
        return _invalid(f"overall: {obj.get('overall')!r}")
    values["overall"] = overall
    if (overall == NA) != (values["prominence"] == "passing"):
        return _invalid("overall n/a and prominence passing disagree")

    voided: dict[str, str] = {}
    for name in QUOTED_ITEMS:
        v, q = values[name], quotes[name]
        if v not in NO_QUOTE and not q.strip():
            voided[name] = "missing"
        elif q.strip() and not quote_found(q, sent_text):
            voided[name] = "not_found"
    for name in voided:
        values[name] = None
    violations = 0
    if values["prominence"] == "passing":
        violations = sum(values[n] not in (None, "none") for n in INDEX_ITEMS)
    return Parsed(values, rebuttal, voided, None, violations)


# --------------------------------------------------------------- mapping ----

SIGNED_MAP = {"-1": -1.0, "0": 0.0, "1": 1.0}
OTHERS_MAP = {"criticism": -1.0, "praise": 1.0, "both": 0.0}
OUTCOME_MAP = {"failure": -1.0, "success": 1.0, "mixed": 0.0}


def item_value(
    name: str, value: str | None, rebuttal: bool | None = None
) -> float | None:
    """One item's signed value in [-1, 1]; None when absent (`none`, voided)."""
    if value is None:
        return None
    if name == "others":
        x = OTHERS_MAP.get(value)
        if x == -1.0 and rebuttal:
            return -0.5
        return x
    if name == "outcome":
        return OUTCOME_MAP.get(value)
    if name in ("journalist", "competence", "integrity", "headline_frame"):
        return SIGNED_MAP.get(value)
    raise ValueError(name)


def call_index(
    values: dict[str, str | None],
    rebuttal: bool | None,
    items: tuple[str, ...] = INDEX_ITEMS,
) -> float | None:
    """The unweighted mean of the present item values (spec § 3.6).

    None if the call is passing or if no item of `items` is present.
    """
    if values.get("prominence") in (None, "passing"):
        return None
    xs = [item_value(n, values.get(n), rebuttal) for n in items]
    xs = [x for x in xs if x is not None]
    return float(statistics.fmean(xs)) if xs else None


# ------------------------------------------------------------ aggregation ----


def majority(values: list[str | None]) -> str | None:
    """A value given by 2 or more calls; `split` if 2+ answers but no such
    value; None if fewer than 2 answers."""
    xs = [v for v in values if v is not None]
    if len(xs) < 2:
        return None
    value, count = Counter(xs).most_common(1)[0]
    if count >= 2:
        return value
    return "split"


def aggregate_index(indexes: list[float | None]) -> dict:
    """Pair `index`: median of the models' indexes, null if fewer than 2."""
    xs = [x for x in indexes if x is not None]
    ok = len(xs) >= 2
    return {
        "n_index": len(xs),
        "index": float(statistics.median(xs)) if ok else None,
        "index_mean": float(statistics.fmean(xs)) if ok else None,
    }


def aggregate_overall(labels: list[str | None]) -> dict:
    """`overall` as in v1: median of the valid labels other than n/a when 2+
    exist; `is_na` when 2+ calls said n/a."""
    scored = [int(x) for x in labels if x is not None and x != NA]
    ok = len(scored) >= 2
    return {
        "n_overall": len(scored),
        "overall_is_na": sum(x == NA for x in labels) >= 2,
        "overall": float(statistics.median(scored)) if ok else None,
        "overall_mean": float(statistics.fmean(scored)) if ok else None,
    }


# --------------------------------------------------------------- sampling ----


def largest_remainder(sizes: dict, total: int) -> dict:
    """Proportional allocation of `total` over strata of `sizes`, ties by key."""
    n_all = sum(sizes.values())
    share = {k: v / n_all * total for k, v in sizes.items()}
    alloc = {k: min(int(s), sizes[k]) for k, s in share.items()}
    rest = sorted(sizes, key=lambda k: (-(share[k] - int(share[k])), str(k)))
    i = 0
    while sum(alloc.values()) < total and i < 10 * len(rest):
        k = rest[i % len(rest)]
        if alloc[k] < sizes[k]:
            alloc[k] += 1
        i += 1
    return alloc
