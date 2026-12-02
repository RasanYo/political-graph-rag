"""How an article depicts an entity, scored by LLMs: the pure part.

Prompt building, masking, `leak_count`, response validation, cache keys and the
per-pair aggregation rules of `docs/tone_llm_spec.md`. Nothing here does I/O
except reading the codebook file; the network and the database live in
`scripts/08_score_tone_llm.py` and `mediapos.tone_store`.

The aggregation here is the reference implementation of the `tone_pairs` view
(`supabase/migrations/*_tone_calls_v2.sql`). Both must follow the same rules.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from .config import REPO_ROOT

CODEBOOK_PATH = REPO_ROOT / "docs" / "tone_codebook.md"
CODEBOOK_START = "## The question"

# Slot -> dated OpenRouter snapshot. `temperature` None means "omit it".
MODELS: dict[str, dict] = {
    "haiku": {"id": "anthropic/claude-haiku-5.5-20261007", "temperature": None},
    "mistral": {"id": "mistralai/mistral-small-2603", "temperature": 0},
    "qwen": {"id": "qwen/qwen3.8-flash-20260826", "temperature": 0},
}
# The spec's stand-in if qwen fails the instrument-health bar (§ 9).
STANDIN = {"luna": {"id": "openai/gpt-6-luna-20260922", "temperature": 0}}
MAX_TOKENS = 400
CONDITIONS = ("unmasked", "masked")

LABELS = (-2, -1, 0, 1, 2, "n/a")
NA = "n/a"
CUES = (
    "headline_lead",
    "author_wording",
    "competence",
    "integrity",
    "outcome",
    "criticism_by_others",
    "praise_by_others",
    "rebuttal",
    "platform",
    "irony_ridicule",
    "association",
    "passing_mention",
)
MASKS = {"person": "Person A", "organization": "Organisation A"}

# Byte-exact: its sha256 is `prompt_sha`, part of every cache key.
USER_TEMPLATE = """Target: {target}
Type: {kind}
{spellings_line}

Article:
{text}"""

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "label": {
            "anyOf": [
                {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
                {"type": "string", "enum": [NA]},
            ]
        },
        "quotes": {"type": "array", "items": {"type": "string"}},
        "cues": {"type": "array", "items": {"type": "string", "enum": list(CUES)}},
    },
    "required": ["label", "quotes", "cues"],
    "additionalProperties": False,
}
RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "tone_label", "strict": True, "schema": RESPONSE_SCHEMA},
}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def codebook_text(path: Path = CODEBOOK_PATH) -> str:
    """The system prompt: the codebook from `## The question` to the end."""
    full = path.read_text(encoding="utf-8")
    start = full.index(CODEBOOK_START)
    return full[start:]


PROMPT_SHA = sha256(USER_TEMPLATE)


# ---------------------------------------------------------------- masking ----


def merge_spans(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sort spans and merge the ones that overlap or touch."""
    merged: list[list[int]] = []
    for s, e in sorted(spans):
        if merged and s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def mask_text(text: str, spans: list[tuple[int, int]], replacement: str) -> str:
    """Replace every span with `replacement`, last to first so offsets hold."""
    for s, e in reversed(merge_spans(spans)):
        text = text[:s] + replacement + text[e:]
    return text


def leak_terms(spellings: list[str], kind: str, label: str | None) -> list[str]:
    """The strings whose presence after masking counts as a leak.

    Any spelling of the target of three or more characters, plus the surname
    (the last word of the Wikidata label) for a person.
    """
    terms = {s for s in spellings if len(s) >= 3}
    if kind == "person" and label:
        surname = label.split()[-1]
        if len(surname) >= 3:
            terms.add(surname)
    return sorted(terms, key=lambda t: (-len(t), t))


def leak_count(masked: str, terms: list[str]) -> int:
    """Non-overlapping occurrences of any term, on word boundaries, case-sensitive.

    Longest terms are tried first, so "Christoph Blocher" counts once, not
    twice with "Blocher".
    """
    if not terms:
        return 0
    pattern = r"(?<!\w)(?:" + "|".join(re.escape(t) for t in terms) + r")(?!\w)"
    return len(re.findall(pattern, masked))


# ---------------------------------------------------------------- prompts ----


@dataclass(frozen=True)
class Pair:
    article_id: str
    entity: str
    kind: str  # person | organization
    label: str | None  # Wikidata label of the entity
    spans: tuple[tuple[int, int], ...]
    spellings: tuple[str, ...]  # every distinct spelling, most frequent first


def spellings_by_frequency(mentions: list[tuple[int, str]]) -> list[str]:
    """Distinct mention strings, most frequent first, ties by first occurrence."""
    counts = Counter(m for _, m in mentions)
    first = {}
    for start, m in sorted(mentions):
        first.setdefault(m, start)
    return sorted(counts, key=lambda m: (-counts[m], first[m]))


def build_user_prompt(text: str, pair: Pair, condition: str) -> tuple[str, int | None]:
    """The user message and, for `masked`, its `leak_count`."""
    if condition == "unmasked":
        target, *others = pair.spellings
        line = f"Also referred to as: {', '.join(others)}" if others else ""
        prompt = USER_TEMPLATE.format(
            target=target, kind=pair.kind, spellings_line=line, text=text
        )
        return prompt, None
    if condition != "masked":
        raise ValueError(condition)
    mask = MASKS[pair.kind]
    masked = mask_text(text, list(pair.spans), mask)
    leaks = leak_count(masked, leak_terms(list(pair.spellings), pair.kind, pair.label))
    prompt = USER_TEMPLATE.format(
        target=mask, kind=pair.kind, spellings_line="", text=masked
    )
    return prompt, leaks


def article_of_prompt(prompt: str) -> str:
    """The article text inside a user prompt: what quotes are checked against."""
    return prompt.split("\n\nArticle:\n", 1)[1]


def build_pairs(mentions: pd.DataFrame, entities: pd.DataFrame) -> list[Pair]:
    """One Pair per (article, entity) in `mentions`, in a stable order.

    The one `mixed` entity (a person also tagged as an organisation role) is a
    Wikidata human, so it is scored as a person.
    """
    ent = entities.set_index("entity")
    pairs = []
    for (aid, entity), g in mentions.sort_values(["id", "start"]).groupby(
        ["id", "entity"], sort=True
    ):
        kind = ent.at[entity, "kind"]
        kind = "person" if kind == "mixed" else kind
        spans = tuple(zip(g["start"].tolist(), g["end"].tolist(), strict=True))
        spellings = spellings_by_frequency(
            list(zip(g["start"].tolist(), g["mention"].tolist(), strict=True))
        )
        pairs.append(
            Pair(
                str(aid),
                str(entity),
                kind,
                ent.at[entity, "label"],
                spans,
                tuple(spellings),
            )
        )
    return pairs


# ------------------------------------------------------------------- keys ----


def call_key(
    article_id: str,
    entity: str,
    model: str,
    condition: str,
    replicate: int,
    codebook_sha: str,
    prompt_sha: str,
) -> str:
    """sha256 of the seven fields that identify a call (spec § 3.7)."""
    parts = [
        article_id,
        entity,
        model,
        condition,
        int(replicate),
        codebook_sha,
        prompt_sha,
    ]
    return sha256(json.dumps(parts, ensure_ascii=False))


# ------------------------------------------------------------- validation ----


# Invisible format characters (soft hyphen, zero-width): the cleaned text holds
# soft hyphens in 14 articles and models never copy them. Dropped on both sides,
# like whitespace; any visible character must still match exactly.
INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\ufeff"))


def collapse_ws(text: str) -> str:
    return " ".join(text.translate(INVISIBLE).split())


def quote_found(quote: str, text: str) -> bool:
    """A quote counts when found verbatim in `text` after collapsing whitespace."""
    q = collapse_ws(quote)
    return bool(q) and q in collapse_ws(text)


@dataclass
class Parsed:
    label: int | None
    is_na: bool | None
    quotes: list[str] | None
    cues: list[str] | None
    n_quotes: int | None
    n_quotes_valid: int | None
    error: str | None

    @property
    def valid(self) -> bool:
        return self.error is None


def parse_content(content: str | None) -> dict:
    """The JSON object in a model's message; tolerates a ```json fence."""
    if content is None:
        raise ValueError("empty content")
    s = content.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError("not a JSON object")
    return obj


def validate(content: str | None, sent_text: str) -> Parsed:
    """Apply the four validity rules of spec § 3.5 to one response."""
    try:
        obj = parse_content(content)
    except (ValueError, json.JSONDecodeError) as e:
        return Parsed(None, None, None, None, None, None, f"unparsable: {e}"[:200])

    label = obj.get("label")
    quotes = obj.get("quotes")
    cues = obj.get("cues")
    if not isinstance(quotes, list) or not all(isinstance(q, str) for q in quotes):
        return Parsed(None, None, None, None, None, None, "schema: quotes")
    if not isinstance(cues, list) or not all(isinstance(c, str) for c in cues):
        return Parsed(None, None, quotes, None, None, None, "schema: cues")

    n_valid = sum(quote_found(q, sent_text) for q in quotes)
    base = dict(quotes=quotes, cues=cues, n_quotes=len(quotes), n_quotes_valid=n_valid)

    # bool is an int subclass: True must not pass as label 1.
    if isinstance(label, bool) or label not in LABELS or isinstance(label, float):
        return Parsed(None, None, **base, error=f"label: {label!r}"[:200])
    bad_cues = [c for c in cues if c not in CUES]
    if bad_cues:
        return Parsed(None, None, **base, error=f"cues: {bad_cues}"[:200])
    if label == NA:
        return Parsed(None, True, **base, error=None)
    if n_valid == 0:
        return Parsed(None, None, **base, error="no valid quote")
    return Parsed(int(label), False, **base, error=None)


# ------------------------------------------------------------ aggregation ----


def aggregate(labels: list[int | str | None]) -> dict:
    """Spec § 3.6 for one (pair, condition): labels of the models, one each.

    `None` is an invalid call, "n/a" a valid n/a, an int a valid label.
    """
    scored = [x for x in labels if isinstance(x, int) and not isinstance(x, bool)]
    n_na = sum(x == NA for x in labels)
    n_valid = len(scored)
    ok = n_valid >= 2
    return {
        "n_valid": n_valid,
        "is_na": n_na >= 2,
        "median": float(statistics.median(scored)) if ok else None,
        "mean": float(statistics.fmean(scored)) if ok else None,
    }


def call_value(label: object, is_na: object, error: object) -> int | str | None:
    """One call as `aggregate` sees it: None if invalid, "n/a", or an int."""
    if isinstance(error, str):
        return None
    if is_na is True or is_na == 1:
        return NA
    if label is None or pd.isna(label):
        return None
    return int(label)


def pair_table(calls: pd.DataFrame, slots: list[str]) -> pd.DataFrame:
    """The `tone_pairs` view, computed in Python from valid and invalid calls.

    `calls` needs: article_id, entity, replicate, codebook_sha, prompt_sha,
    condition, model, label, is_na, error, leak_count. Grouped by codebook and
    prompt hash too, so pilot rows never mix with the frozen run.
    """
    calls = calls.copy()
    calls["value"] = [
        call_value(lab, na, err)
        for lab, na, err in zip(
            calls["label"], calls["is_na"], calls["error"], strict=True
        )
    ]
    keys = ["article_id", "entity", "replicate", "codebook_sha", "prompt_sha"]
    rows = []
    for k, g in calls.groupby(keys, sort=True):
        row = dict(zip(keys, k, strict=True))
        delta_parts = {}
        for cond, prefix in (("unmasked", "u"), ("masked", "m")):
            gc = g[g["condition"] == cond]
            by_model = dict(zip(gc["model"], gc["value"], strict=True))
            for slot in slots:
                v = by_model.get(slot)
                row[f"{prefix}_{slot}"] = v if isinstance(v, int) else None
            agg = aggregate([by_model[s] for s in by_model if s in slots])
            for name, val in agg.items():
                row[f"{prefix}_{name}"] = val
            delta_parts[cond] = agg["median"]
        u, m = delta_parts["unmasked"], delta_parts["masked"]
        row["delta_median"] = None if u is None or m is None else u - m
        leak = g.loc[g["condition"] == "masked", "leak_count"].dropna()
        row["m_leak_count"] = int(leak.max()) if len(leak) else None
        rows.append(row)
    return pd.DataFrame(rows)
