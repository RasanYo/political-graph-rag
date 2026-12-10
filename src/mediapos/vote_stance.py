"""Vote axes, article stance and the B / B* indices: the pure part.

Spec: docs/vote_stance_spec.md. Codebook (both system prompts and both user
templates, verbatim): docs/vote_stance_codebook.md.

Everything here is a pure function of its arguments, except reading the
codebook file. The network, the cache files, the bucket and the database live
in scripts/28_vote_axes.py, 29_article_stance.py and 30_vote_stance_indices.py.

`majority_label` is the reference implementation of the `article_stance` view
(supabase/migrations/20261210120000_vote_stance.sql); the store phase checks
that both give the same row for every pair.

B describes the push of an outlet's coverage on one vote. It is never read as
the outlet's recommendation, intent or influence (spec § 1).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .config import REPO_ROOT
from .tone_llm import quote_found

CODEBOOK_PATH = REPO_ROOT / "docs" / "vote_stance_codebook.md"
API_URL = "https://api.swissai.svc.cscs.ch/v1/chat/completions"
API_KEY_ENV = "SWISSAI_RESEARCH_API_KEY"

# Spec § 3.1. Slot -> Swiss AI model id. The stand-in replaces a slot that does
# not answer at the probe or fails the health bar.
MODELS: dict[str, str] = {
    "gptoss": "RCP-AIaaS/openai/gpt-oss-120b",
    "glm": "CSCS-Inference/zai-org/GLM-5.3",
    "kimi": "RCP-AIaaS/moonshotai/Kimi-K3.1-Pro",
}
STANDIN: dict[str, str] = {"deepseek": "RCP-AIaaS/deepseek-ai/DeepSeek-V4.1-Flash-1017"}

# Spec § 3.2.
MAX_TOKENS_AXES = 1_500
MAX_TOKENS_STANCE = 1_000
CONCURRENCY_START, CONCURRENCY_MAX = 4, 16

AXES = ("left_right", "welfare", "environment", "eu_openness", "migration", "economy")
THEMATIC = AXES[1:]
NA = "n/a"
AXIS_VALUES = ("-1", "0", "1")
DB_AXIS = {"left_right": "lr"}  # votes column name, where it differs

LABELS = ("pro", "con", "mixed", "neutral", "no_argument")
VALUE = {"pro": 1, "con": -1, "mixed": 0, "neutral": 0, "no_argument": None}
# The four classes that matter for B (spec § 6, gate).
CLASS4 = {
    "pro": "pro",
    "con": "con",
    "mixed": "zero",
    "neutral": "zero",
    "no_argument": "no_argument",
}

N_BOOT = 2_000
BOOT_LEVEL = 0.90
THIN = 5  # provisional (spec § 11)


# --------------------------------------------------------------- codebook ----


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _between(full: str, part: str) -> str:
    start = f"<!-- begin {part} -->\n"
    end = f"<!-- end {part} -->"
    i = full.index(start) + len(start)
    return full[i : full.index(end, i)]


def _template(full: str, heading: str) -> str:
    """The fenced block that follows `heading` (Part A or Part B)."""
    section = full[full.index(heading) :]
    m = re.search(r"\*\*User template\*\*[^\n]*\n\n```\n(.*?)```", section, re.S)
    if m is None:
        raise ValueError(f"no user template after {heading!r}")
    return m.group(1)


def load_codebook(path: Path = CODEBOOK_PATH) -> dict[str, str]:
    """Both system prompts (between their markers) and both user templates."""
    full = path.read_text(encoding="utf-8")
    return {
        "axes_system": _between(full, "vote_axes"),
        "stance_system": _between(full, "article_stance"),
        "axes_template": _template(full, "## Part A"),
        "stance_template": _template(full, "## Part B"),
    }


CODEBOOK = load_codebook()
AXES_CODEBOOK_SHA = sha256(CODEBOOK["axes_system"])
STANCE_CODEBOOK_SHA = sha256(CODEBOOK["stance_system"])
AXES_PROMPT_SHA = sha256(CODEBOOK["axes_template"])
STANCE_PROMPT_SHA = sha256(CODEBOOK["stance_template"])


# ---------------------------------------------------------------- schemas ----


def _axis_item(values: list) -> dict:
    return {
        "type": "object",
        "properties": {"value": {"enum": values}, "reason": {"type": "string"}},
        "required": ["value", "reason"],
        "additionalProperties": False,
    }


AXES_SCHEMA = {
    "type": "object",
    "properties": {
        "left_right": _axis_item([-1, 0, 1]),
        **{a: _axis_item([-1, 0, 1, NA]) for a in THEMATIC},
    },
    "required": list(AXES),
    "additionalProperties": False,
}

STANCE_SCHEMA = {
    "type": "object",
    "properties": {
        "label": {"enum": list(LABELS)},
        "evidence": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["label", "evidence", "reason"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------- prompts ----


def axes_prompt(vote: dict) -> str:
    """Part A user message for one vote (`vote_id, date, type, title_*`)."""
    return CODEBOOK["axes_template"].format(
        vote_id=vote["vote_id"],
        date=str(vote["date"]),
        type=vote["type"],
        title_de=vote["title_de"],
        title_fr=vote["title_fr"],
        title_en=vote["title_en"],
    )


def lag_phrase(lag_days: int) -> str:
    lag = int(lag_days)
    if lag == 0:
        return "on the voting day"
    n = abs(lag)
    unit = "day" if n == 1 else "days"
    return f"{n} {unit} {'before' if lag < 0 else 'after'} the voting day"


def stance_prompt(article: dict, proposal_title: str) -> str:
    """Part B user message. `proposal_title` is in the article's language."""
    return CODEBOOK["stance_template"].format(
        proposal_title=proposal_title,
        voting_day=str(article["voting_day"]),
        local_date=str(article["local_date"]),
        lag_phrase=lag_phrase(article["lag_days"]),
        head=article.get("head") or "",
        subhead=article.get("subhead") or "",
        body=article.get("body") or "",
    )


def sent_text(article: dict) -> str:
    """The article part of the prompt, where evidence must be found."""
    return "\n".join(article.get(c) or "" for c in ("head", "subhead", "body"))


# ------------------------------------------------------------------- keys ----


def call_key(
    unit: Sequence[str],
    model_id: str,
    replicate: int,
    codebook_sha: str,
    prompt_sha: str,
) -> str:
    """sha256 of (unit ids, model id, replicate, codebook_sha, prompt_sha), § 3.5."""
    parts = [[str(u) for u in unit], model_id, int(replicate), codebook_sha, prompt_sha]
    return sha256(json.dumps(parts, ensure_ascii=False))


def axes_key(vote_id: str, model_id: str, replicate: int = 0) -> str:
    return call_key([vote_id], model_id, replicate, AXES_CODEBOOK_SHA, AXES_PROMPT_SHA)


def stance_key(article_id: str, vote_id: str, model_id: str, replicate: int = 0) -> str:
    return call_key(
        [article_id, vote_id],
        model_id,
        replicate,
        STANCE_CODEBOOK_SHA,
        STANCE_PROMPT_SHA,
    )


# ------------------------------------------------------------- validation ----


def first_json_object(content: str | None) -> dict:
    """The first JSON object in an answer (a ```json fence or prose around it).

    Raises ValueError when there is none.
    """
    if content is None or not content.strip():
        raise ValueError("empty content")
    s = content.strip()
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", s):
        try:
            obj, _ = dec.raw_decode(s, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError("no JSON object")


def _axis_value(raw: object, allow_na: bool) -> str | None:
    """'-1' | '0' | '1' | 'n/a', or None when outside the closed list.

    Integers given as strings are accepted; booleans and floats are not.
    """
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return str(raw) if str(raw) in AXIS_VALUES else None
    if isinstance(raw, str):
        v = raw.strip()
        if v.startswith("+"):
            v = v[1:]
        if v in AXIS_VALUES:
            return v
        if allow_na and v.lower() == NA:
            return NA
    return None


@dataclass
class AxesParsed:
    values: dict[str, str | None]
    reasons: dict[str, str]
    error: str | None

    @property
    def valid(self) -> bool:
        return self.error is None


def validate_axes(content: str | None, finished: bool = True) -> AxesParsed:
    """Spec § 3.4, vote axes. An invalid call has every value None."""
    empty = dict.fromkeys(AXES)

    def bad(msg: str) -> AxesParsed:
        return AxesParsed(empty, {}, msg[:200])

    if not finished:
        return bad("truncated: the answer did not finish")
    try:
        obj = first_json_object(content)
    except ValueError as e:
        return bad(f"unparsable: {e}")
    values, reasons = {}, {}
    for axis in AXES:
        item = obj.get(axis)
        if isinstance(item, dict):
            raw, reason = item.get("value"), item.get("reason")
        else:
            raw, reason = item, None
        if axis not in obj:
            return bad(f"{axis}: missing")
        v = _axis_value(raw, allow_na=axis != "left_right")
        if v is None:
            return bad(f"{axis}: {raw!r}")
        values[axis] = v
        if isinstance(reason, str):
            reasons[axis] = reason
    return AxesParsed(values, reasons, None)


@dataclass
class StanceParsed:
    label: str | None
    quote_ok: bool | None  # None for no_argument or an invalid call
    error: str | None
    evidence: str = ""  # kept in memory only; never written to a committed file
    reason: str = ""

    @property
    def valid(self) -> bool:
        return self.error is None


def validate_stance(
    content: str | None, text: str, finished: bool = True
) -> StanceParsed:
    """Spec § 3.4, article stance.

    Valid: the JSON parses and `label` is one of the five. A failed evidence
    check (empty, or not found verbatim after collapsing whitespace and
    ignoring U+00AD) does not void the label: it sets `quote_ok` False.
    """
    if not finished:
        return StanceParsed(None, None, "truncated: the answer did not finish")
    try:
        obj = first_json_object(content)
    except ValueError as e:
        return StanceParsed(None, None, f"unparsable: {e}"[:200])
    label = obj.get("label")
    if isinstance(label, str):
        label = label.strip()
    if label not in LABELS:
        return StanceParsed(None, None, f"label: {label!r}"[:200])
    evidence = obj.get("evidence")
    evidence = evidence if isinstance(evidence, str) else ""
    reason = obj.get("reason")
    reason = reason if isinstance(reason, str) else ""
    if label == "no_argument":
        return StanceParsed(label, None, None, evidence, reason)
    ok = bool(evidence.strip()) and quote_found(evidence, text)
    return StanceParsed(label, ok, None, evidence, reason)


# ------------------------------------------------------------- majorities ----


def majority_axis(values: Sequence[str | None]) -> tuple[str | None, str]:
    """Kept value and status of one axis over the valid calls (§ 4.1).

    Returns (value, status): value '-1' | '0' | '1' | 'n/a' | None, status
    'unanimous' (3 agree), 'majority' (2 agree) or 'split' (value None).
    """
    valid = [v for v in values if v is not None]
    if not valid:
        return None, "split"
    top, n = Counter(valid).most_common(1)[0]
    if n >= 2:
        return top, "unanimous" if n >= 3 else "majority"
    return None, "split"


def majority_label(labels: Sequence[str | None]) -> tuple[str | None, str]:
    """Kept label and status of one (article, vote) over the valid calls (§ 4.2).

    'incomplete' with fewer than 2 valid calls, else 'unanimous' (3 agree),
    'majority' (2 agree) or 'split'. Same rule as the `article_stance` view.
    """
    valid = [x for x in labels if x is not None]
    if len(valid) < 2:
        return None, "incomplete"
    top, n = Counter(valid).most_common(1)[0]
    if n >= 3:
        return top, "unanimous"
    if n == 2:
        return top, "majority"
    return None, "split"


def label_value(label: str | None) -> int | None:
    return None if label is None else VALUE[label]


def axis_number(value: str | None) -> int | None:
    """'-1' | '0' | '1' -> int; 'n/a', None or NaN (split) -> None."""
    if value is None or (isinstance(value, float) and math.isnan(value)) or value == NA:
        return None
    return int(value)


# ---------------------------------------------------------------- indices ----


def counts(labels: Sequence[str | None]) -> dict[str, int]:
    """Kept labels of one cell (None = split or incomplete) -> the § 4.3 counts."""
    c = Counter(labels)
    out = {
        "n_pro": c["pro"],
        "n_con": c["con"],
        "n_mixed": c["mixed"],
        "n_neutral": c["neutral"],
        "n_noarg": c["no_argument"],
        "n_split": c[None],
    }
    out["n_counted"] = out["n_pro"] + out["n_con"] + out["n_mixed"] + out["n_neutral"]
    return out


def b_index(n_pro: int, n_con: int, n_mixed: int, n_neutral: int) -> float | None:
    """B = (pro − con) / (pro + con + 2 (neutral + mixed)); None if nothing counts."""
    denom = n_pro + n_con + 2 * (n_neutral + n_mixed)
    if n_pro + n_con + n_mixed + n_neutral == 0:
        return None
    return (n_pro - n_con) / denom


def b_of_labels(labels: Sequence[str | None]) -> float | None:
    c = counts(labels)
    return b_index(c["n_pro"], c["n_con"], c["n_mixed"], c["n_neutral"])


def b_star(b: float | None, axis_value: int | None) -> float | None:
    """B × the axis value. None when B is None or the axis is n/a or split; 0 counts."""
    if b is None or axis_value is None:
        return None
    return b * axis_value + 0.0  # + 0.0: no negative zero when the value is 0


def bootstrap_b(
    labels: Sequence[str | None],
    n: int = N_BOOT,
    seed: int = 0,
    level: float = BOOT_LEVEL,
) -> tuple[float | None, float | None]:
    """Percentile interval of B, the cell's articles resampled with replacement.

    Every article of the cell is resampled (including no_argument and split),
    so a draw can count fewer articles than the cell; a draw with nothing
    counted has no B and is left out. None when the cell has no counted article.
    """
    if b_of_labels(labels) is None:
        return None, None
    code = {"pro": 0, "con": 1, "mixed": 2, "neutral": 2}
    arr = np.array([code.get(x, 3) for x in labels])  # 3: no_argument or split
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n, len(arr)))
    draws = arr[idx]
    pro = (draws == 0).sum(axis=1)
    con = (draws == 1).sum(axis=1)
    zero = (draws == 2).sum(axis=1)
    denom = pro + con + 2 * zero
    with np.errstate(invalid="ignore", divide="ignore"):
        b = np.where(denom > 0, (pro - con) / np.where(denom > 0, denom, 1), np.nan)
    tail = (1 - level) / 2 * 100
    lo, hi = np.nanpercentile(b, [tail, 100 - tail])
    return float(lo), float(hi)


def scale_interval(
    lo: float | None, hi: float | None, axis_value: int | None
) -> tuple[float | None, float | None]:
    """The B interval times the axis value (bounds swapped when it is −1)."""
    if lo is None or hi is None or axis_value is None:
        return None, None
    a, b = lo * axis_value + 0.0, hi * axis_value + 0.0
    return (min(a, b), max(a, b))


def period_mean(
    values: Sequence[float | None], thin: Sequence[bool]
) -> tuple[float | None, int]:
    """Mean over the votes with a value and a cell that is not thin; and n_votes."""
    kept = [
        v
        for v, t in zip(values, thin, strict=True)
        if v is not None and not (isinstance(v, float) and math.isnan(v)) and not t
    ]
    return (float(np.mean(kept)) if kept else None), len(kept)


# ----------------------------------------------------------------- checks ----


def party_rule(rec_sps: str, rec_gps: str, rec_svp: str) -> int:
    """+1 if SP and Greens say yes and SVP no; −1 for the reverse; else 0 (§ 6).

    It checks the left–right coding; it never sets a value.
    """
    if rec_sps == "yes" and rec_gps == "yes" and rec_svp == "no":
        return 1
    if rec_sps == "no" and rec_gps == "no" and rec_svp == "yes":
        return -1
    return 0


def midranks(x: Sequence[float]) -> np.ndarray:
    return pd.Series(np.asarray(x, dtype=float)).rank(method="average").to_numpy()


def spearman_exact(x: Sequence[float], y: Sequence[float]) -> tuple[float, float]:
    """Spearman's ρ (midranks) and its exact two-sided permutation p.

    Every one of the n! pairings of x with y is counted, by a dynamic program
    over the sets of y positions already used (2^n states), so n up to ~16 is
    exact without enumerating. p = share of pairings with |ρ| ≥ |ρ observed|.
    """
    rx, ry = midranks(x), midranks(y)
    n = len(rx)
    if n != len(ry) or n < 3:
        raise ValueError("need two sequences of the same length, n >= 3")
    # Doubled midranks are integers, so sums of products are exact integers.
    ax, ay = np.rint(2 * rx).astype(np.int64), np.rint(2 * ry).astype(np.int64)
    sx = float(np.sqrt(((rx - rx.mean()) ** 2).sum()))
    sy = float(np.sqrt(((ry - ry.mean()) ** 2).sum()))
    if sx == 0 or sy == 0:
        return float("nan"), float("nan")

    def rho_of(sum_products: int) -> float:  # sum of (2rx)(2ry)
        return (sum_products / 4 - n * rx.mean() * ry.mean()) / (sx * sy)

    obs = int((ax * ay).sum())
    rho = rho_of(obs)
    max_sum = int(np.sort(ax)[::-1] @ np.sort(ay)[::-1])
    width = max_sum + 1
    dist = {0: np.zeros(width, dtype=np.float64)}
    dist[0][0] = 1.0
    for mask in range(1 << n):
        d = dist.pop(mask, None)
        if d is None:
            continue
        i = bin(mask).count("1")
        if i == n:
            final = d
            continue
        for j in range(n):
            if mask & (1 << j):
                continue
            shift = int(ax[i] * ay[j])
            nxt = mask | (1 << j)
            if nxt not in dist:
                dist[nxt] = np.zeros(width, dtype=np.float64)
            dist[nxt][shift:] += d[: width - shift]
    total = final.sum()
    sums = np.nonzero(final)[0]
    rhos = np.array([rho_of(int(s)) for s in sums])
    extreme = np.abs(rhos) >= abs(rho) - 1e-12
    p = float(final[sums[extreme]].sum() / total)
    return float(rho), p


# ------------------------------------------------------------ sampling ----


def systematic_sample(
    frame: pd.DataFrame, by: list[str], n: int, seed: int = 0
) -> pd.DataFrame:
    """`n` rows, implicitly stratified on `by`: rows ordered by `by` then a
    seeded random key, and taken at equal steps from a seeded random start.

    Each stratum gets its share of the sample to within one row.
    """
    rng = np.random.default_rng(seed)
    f = frame.assign(_r=rng.random(len(frame))).sort_values([*by, "_r"], kind="stable")
    step = len(f) / n
    start = rng.random() * step
    pos = [int(start + k * step) for k in range(n)]
    return f.iloc[pos].drop(columns="_r")
