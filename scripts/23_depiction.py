"""How each outlet depicts each actor of the 2021 votes, item by item, name masked.

    .venv/bin/python -u scripts/23_depiction.py PHASE [--dry-run]

Spec: docs/depiction_spec.md. Codebook (system prompt): docs/depiction_codebook.md.

Phases, in order:
- inputs (P0): the NER tables, the article text checked against the pull
  manifest, every span checked (`text[start:end] == mention`), the samples
  (unmasked, replicates, pilot; seed 0), the ZDR endpoint list and one call per
  model on an invented case. `--dry-run` writes 3 prompts to
  data/interim/depiction/dryrun/ for review (never committed).
- fixtures (P1): the 8 invented cases of tests/fixtures/depiction_cases.json,
  each model against the expected items.
- pilot (P2): 60 pairs (30 de, 30 fr) x 3 models, masked; gate and cost
  projection.
- masked (P3), unmasked (P4), replicates (P4): the calls.
- store (P5): Supabase `depiction_calls` (no quote, no text), read back, and
  the `depiction_pairs` view against the Python aggregation.
- checks (P6): spec § 5, written to data/out/depiction.json.

Every answered call is appended at once to data/interim/depiction/calls_<model>.jsonl
(mediapos.entity_run.Model); rerunning a phase calls only the missing keys.
The log holds counts, ETA and spend, never text. Hard cap: $60 over every call
in that directory.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import subprocess
import sys
import time
from collections import Counter
from datetime import UTC, datetime

import httpx
import krippendorff
import numpy as np
import pandas as pd

from mediapos import depiction as dp
from mediapos import entity_run as er
from mediapos.config import DATA_INTERIM, DATA_OUT, REPO_ROOT

WORK = DATA_INTERIM / "depiction"
LOGS = WORK / "logs"
STATE = WORK / "state.json"
CALLS = WORK / "calls.parquet"  # parsed calls, with items (no quote, no text)
PAIRS = WORK / "pairs.parquet"
INPUTS = WORK / "pairs_input.parquet"  # one row per (article, entity), no text
OUT = DATA_OUT / "depiction.json"
NER = DATA_INTERIM / "ner"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "depiction_cases.json"
MIGRATION = "supabase/migrations/20261206120000_depiction.sql"

SEED = 0
BUDGET_USD = 60.0
N_UNMASKED = 3_000
N_REPLICATES = 300
PILOT_PER_LANGUAGE = 30
N_BOOT = 1_000
PAGE = 1_000

# Bars set in the spec before the run (§ 5, § 8). Never changed after a result.
ALPHA_USE, ALPHA_RELIABLE = 0.667, 0.80
INVALID_MAX = 0.10
VOIDED_MAX = 0.10
FIXTURE_MATCH_MIN = 0.80
EXTERNAL_MIN = 0.80
LEAK_MAX = 0.05

NOMINAL_ITEMS = ("prominence", "voice", "others", "position")
ORDINAL_ITEMS = ("journalist", "outcome", "competence", "integrity", "headline_frame")
ORDINAL_VALUE = {"-1": -1, "0": 0, "1": 1, "failure": -1, "mixed": 0, "success": 1}
PARTY_CLASSES = {"Q7278", "Q3778417"}  # political party, green party
ZDR_URL = "https://openrouter.ai/api/v1/endpoints/zdr"


# ------------------------------------------------------------------ state ----


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(er.nan_to_none(state), indent=2, ensure_ascii=False) + "\n")


def git_commit() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                          cwd=REPO_ROOT).stdout.strip()  # fmt: skip


def slots(state: dict) -> dict[str, dict]:
    """The three model slots, with a stand-in swap recorded in the state."""
    out = dict(dp.MODELS)
    for slot, standin in state.get("standin", {}).items():
        out.pop(slot)
        out[standin] = dp.STANDIN[standin]
    return out


CODEBOOK = dp.codebook_text()
CODEBOOK_SHA = dp.sha256(CODEBOOK)


# ----------------------------------------------------------------- inputs ----


def ner_script():
    spec = importlib.util.spec_from_file_location("ner22", REPO_ROOT / "scripts" / "22_ner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_texts(check: bool) -> tuple[dict[str, str], dict]:
    """Article text from the quarterly Parquet files, sha256-checked (22_ner.py)."""
    meta = pd.read_parquet(NER / "articles.parquet")
    arts, checked = ner_script().load_texts(meta, check=check)
    return dict(zip(arts["id"], arts["text"], strict=True)), checked


def camp_of(kind: str, recommendation: object, party_rec: object) -> str:
    """yes / no / neutral / none, never from a model (spec § 2)."""

    def side(r: str) -> str:
        return r if r in ("yes", "no") else ("neutral" if r in ("free", "blank") else "none")

    if kind == "organization":
        return side(recommendation) if isinstance(recommendation, str) else "none"
    if not isinstance(party_rec, str):
        return "none"
    sides = {side(x.split(":", 1)[1]) for x in party_rec.split(",")} - {"none"}
    return sides.pop() if len(sides) == 1 else "none"


def build_inputs() -> tuple[pd.DataFrame, list[dp.Pair]]:
    ae = pd.read_parquet(NER / "table_article_entities.parquet")
    lk = pd.read_parquet(NER / "mentions_linked.parquet")
    ents = pd.read_parquet(NER / "table_entities.parquet").set_index("entity")
    ve = pd.read_parquet(NER / "table_vote_entities.parquet")
    meta = pd.read_parquet(NER / "articles.parquet").set_index("id")
    summary = json.loads((NER / "summary.json").read_text())
    kinds = pd.read_parquet(NER / "actor_qids.parquet").set_index("actor_code")["kind"].to_dict()

    ve_idx = ve.set_index(["vote_id", "entity"])
    spans = {k: g for k, g in lk.sort_values(["id", "start"]).groupby(["id", "entity"], sort=False)}
    rows, pairs = [], []
    for r in ae.sort_values(["id", "entity"]).itertuples(index=False):
        e = ents.loc[r.entity]
        g = spans[(r.id, r.entity)]
        qid = e["qid"] if isinstance(e["qid"], str) else None
        classes = set(summary.get(qid, {}).get("classes") or []) if qid else set()
        code = e["actor_code"] if isinstance(e["actor_code"], str) else None
        is_party = bool(classes & PARTY_CLASSES) or kinds.get(code) == "party"
        labels = tuple(x for x in (e["label_de"], e["label_fr"]) if isinstance(x, str))
        pair = dp.Pair(
            article_id=r.id,
            entity=r.entity,
            entity_id=r.entity_id,
            kind=e["type"],
            language=r.language,
            spans=tuple(zip(g["start"].tolist(), g["end"].tolist(), strict=True)),
            spellings=tuple(dp.spellings_by_frequency(
                list(zip(g["start"].tolist(), g["mention"].tolist(), strict=True)))),  # fmt: skip
            labels=labels,
            is_party=is_party,
        )
        v = ve_idx.loc[(r.vote_id, r.entity)]
        rows.append({
            "article_id": r.id, "entity": r.entity, "entity_id": r.entity_id,
            "vote_id": r.vote_id, "language": r.language,
            "medium_code": meta.at[r.id, "medium_code"], "local_date": meta.at[r.id, "local_date"],
            "role": r.role, "mentions": int(r.mentions), "kind": e["type"], "is_party": is_party,
            "actor_code": code, "recommendation": v["recommendation"],
            "camp": camp_of(e["type"], v["recommendation"], v["party_recommendation"]),
        })  # fmt: skip
        pairs.append(pair)
    return pd.DataFrame(rows), pairs


def check_spans(pairs: list[dp.Pair], texts: dict[str, str]) -> int:
    lk = pd.read_parquet(NER / "mentions_linked.parquet")
    bad = sum(texts[i][s:e] != m for i, s, e, m in zip(lk["id"], lk["start"], lk["end"],
                                                       lk["mention"], strict=True))  # fmt: skip
    if bad:
        raise SystemExit(f"{bad} spans do not match their text: stop before any call")
    return len(lk)


def stratified(frame: pd.DataFrame, by: list[str], total: int) -> list[int]:
    """Row positions of a proportional stratified sample (largest remainder), seed 0."""
    groups = {k: g for k, g in frame.groupby(by, sort=True, dropna=False)}
    alloc = dp.largest_remainder({k: len(g) for k, g in groups.items()}, total)
    out = []
    for k, g in groups.items():
        if alloc[k]:
            out += g.sample(n=alloc[k], random_state=SEED).index.tolist()
    return sorted(out)


def draw_samples(inp: pd.DataFrame) -> dict[str, list[int]]:
    unmasked = stratified(inp, ["language", "medium_code", "role"], N_UNMASKED)
    replicates = stratified(inp, ["language", "medium_code", "role"], N_REPLICATES)
    x = inp.assign(mbin=pd.cut(inp["mentions"], [0, 1, 3, 10_000], labels=["1", "2-3", "4+"]))
    pilot = []
    for lang in ("de", "fr"):
        pilot += stratified(x[x["language"] == lang], ["medium_code", "role", "mbin"],
                            PILOT_PER_LANGUAGE)  # fmt: skip
    return {"unmasked": unmasked, "replicates": replicates, "pilot": sorted(pilot)}


class Inputs:
    """Everything a phase needs, rebuilt from the NER files (no text on disk here)."""

    def __init__(self, check: bool = False):
        self.frame, self.pairs = build_inputs()
        self.texts, self.checked = load_texts(check)
        meta = pd.read_parquet(NER / "articles.parquet").set_index("id")
        self.title = {i: (meta.at[i, "title_de"] if meta.at[i, "language"] == "de"
                          else meta.at[i, "title_fr"]) for i in meta.index}  # fmt: skip

    def prompt(self, k: int, condition: str) -> tuple[str, int | None]:
        p = self.pairs[k]
        return dp.build_user_prompt(self.texts[p.article_id], p, condition,
                                    self.title[p.article_id])  # fmt: skip


# --------------------------------------------------------------- the calls ----


def job_key(pair: dp.Pair, model_id: str, condition: str, replicate: int) -> str:
    return dp.call_key(pair.article_id, pair.entity_id, model_id, condition, replicate,
                       CODEBOOK_SHA, dp.PROMPT_SHA)  # fmt: skip


def make_models(state: dict, budget: er.Budget) -> dict[str, er.Model]:
    return {
        slot: er.Model(cfg["id"], budget, work=WORK, concurrency=cfg["concurrency"],
                       temperature=cfg["temperature"])  # fmt: skip
        for slot, cfg in slots(state).items()
    }


class Tracker:
    """Per-model counts, ETA and spend to the log every 30 s; no text."""

    def __init__(self, label: str, totals: dict[str, int], budget: er.Budget, every: float = 30.0):
        self.label, self.totals, self.budget, self.every = label, totals, budget, every
        self.done = dict.fromkeys(totals, 0)
        self.new = dict.fromkeys(totals, 0)
        self.failed = dict.fromkeys(totals, 0)
        self.t0 = time.monotonic()
        self.spent0 = budget.spent
        self.last = 0.0

    def tick(self, slot: str, new: bool, failed: bool = False) -> None:
        self.done[slot] += 1
        self.new[slot] += new
        self.failed[slot] += failed
        self.report()

    def report(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last < self.every:
            return
        self.last = now
        el = now - self.t0
        done, total = sum(self.done.values()), sum(self.totals.values())
        new = sum(self.new.values())
        rest = total - done
        rate = new / el if el > 0 and new else 0.0
        eta = rest / rate / 60 if rate else float("nan")
        per = " ".join(f"{s}={self.done[s]}/{self.totals[s]}(fail {self.failed[s]})" for s in self.totals)
        line = (f"[{self.label}] {done}/{total} ({done / total:.1%}) {per} | new {new} in "
                f"{el / 60:.1f} min, eta {eta:.1f} min | spent ${self.budget.spent:.3f} "
                f"(this run ${self.budget.spent - self.spent0:.3f})")  # fmt: skip
        print(line, flush=True)
        (LOGS / f"{self.label}.progress.json").write_text(json.dumps({
            "at": datetime.now(UTC).isoformat(timespec="seconds"), "done": done, "total": total,
            "new": new, "elapsed_min": el / 60, "eta_min": None if np.isnan(eta) else eta,
            "spent": self.budget.spent, "failed": sum(self.failed.values()),
        }))  # fmt: skip


async def run_calls(state: dict, inputs: Inputs, plan: list[tuple[int, str, int]], label: str) -> dict:
    """Call every (pair, condition, replicate) of `plan` with every slot.

    Workers per model pull jobs in plan order; a key already in the cache costs
    nothing. A call that keeps failing is counted and left for a rerun. The
    budget stops everything.
    """
    budget = er.Budget(BUDGET_USD, er.spent_so_far(WORK))
    models = make_models(state, budget)
    for slot, m in models.items():
        if m.truncated:
            print(f"[{label}] {slot}: dropped {m.truncated} truncated last line", flush=True)
    tracker = Tracker(label, dict.fromkeys(models, len(plan)), budget)
    print(f"[{label}] {len(plan)} jobs x {len(models)} models, spent so far ${budget.spent:.3f}",
          flush=True)  # fmt: skip
    failures: Counter = Counter()

    async def worker(slot: str, model: er.Model, queue: asyncio.Queue) -> None:
        cfg = slots(state)[slot]
        while True:
            try:
                k, condition, rep = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            key = job_key(inputs.pairs[k], cfg["id"], condition, rep)
            if key in model.rows:
                tracker.tick(slot, new=False)
                continue
            user, _ = inputs.prompt(k, condition)
            try:
                await model.ask(CODEBOOK, user, schema=dp.RESPONSE_SCHEMA,
                                max_tokens=dp.MAX_TOKENS, key=key)  # fmt: skip
            except RuntimeError as e:
                failures[(slot, str(e)[:80])] += 1
                tracker.tick(slot, new=False, failed=True)
                continue
            tracker.tick(slot, new=True)

    try:
        async with asyncio.TaskGroup() as tg:
            for slot, model in models.items():
                queue: asyncio.Queue = asyncio.Queue()
                for job in plan:
                    queue.put_nowait(job)
                for _ in range(slots(state)[slot]["concurrency"]):
                    tg.create_task(worker(slot, model, queue))
    finally:
        tracker.report(force=True)
        for m in models.values():
            await m.close()
    out = {
        "jobs": len(plan),
        "new_calls": sum(tracker.new.values()),
        "failed": {f"{s}: {e}": n for (s, e), n in failures.items()},
        "spent_total": budget.spent,
        "spent_this_run": budget.spent - tracker.spent0,
        "minutes": (time.monotonic() - tracker.t0) / 60,
    }
    print(json.dumps(out), flush=True)
    return out


def masked_plan(inputs: Inputs) -> list[tuple[int, str, int]]:
    """Every pair, masked, replicate 0, sorted by vote then outlet (spec § 3.7)."""
    f = inputs.frame.reset_index()
    f = f.sort_values(["vote_id", "medium_code", "article_id", "entity_id"], kind="stable")
    return [(int(k), "masked", 0) for k in f["index"]]


def all_plans(state: dict, inputs: Inputs) -> dict[str, list[tuple[int, str, int]]]:
    s = state["samples"]
    return {
        "masked": masked_plan(inputs),
        "unmasked": [(k, "unmasked", 0) for k in s["unmasked"]],
        "replicates": [(k, "masked", 1) for k in s["replicates"]],
    }


# ---------------------------------------------------------------- parsing ----


def parse_calls(state: dict, inputs: Inputs, plan: list[tuple[int, str, int]] | None = None) -> pd.DataFrame:
    """One row per answered call of the plan (all plans by default), parsed.

    Quotes are checked against the text sent, rebuilt byte for byte; no quote
    and no text is kept in the result.
    """
    if plan is None:
        plan = sorted({j for p in all_plans(state, inputs).values() for j in p})
    cache = {}
    for slot, cfg in slots(state).items():
        rows, _ = er.read_cache(er.cache_path(cfg["id"], WORK))
        cache[slot] = {r["key"]: r for r in rows}
    out = []
    prompts: dict[tuple[int, str], tuple[str, int | None]] = {}
    f = inputs.frame
    for k, condition, rep in plan:
        pair = inputs.pairs[k]
        for slot, cfg in slots(state).items():
            key = job_key(pair, cfg["id"], condition, rep)
            row = cache[slot].get(key)
            if row is None:
                continue
            if (k, condition) not in prompts:
                prompts.clear()
                prompts[(k, condition)] = inputs.prompt(k, condition)
            user, leaks = prompts[(k, condition)]
            if not row["finished"]:
                parsed = dp._invalid("unfinished (max_tokens or provider stop)")
            else:
                parsed = dp.validate(row["text"], dp.article_of_prompt(user))
            rec = {
                "key": key, "pair": k, "article_id": pair.article_id, "entity_id": pair.entity_id,
                "vote_id": f.at[k, "vote_id"], "language": pair.language,
                "medium_code": f.at[k, "medium_code"], "role": f.at[k, "role"],
                "kind": pair.kind, "camp": f.at[k, "camp"], "mentions": f.at[k, "mentions"],
                "model": slot, "model_id": cfg["id"], "served_model": row.get("served_model"),
                "provider": row.get("provider"), "condition": condition, "replicate": rep,
                "codebook_sha": CODEBOOK_SHA, "prompt_sha": dp.PROMPT_SHA,
                "leak_count": leaks, "error": parsed.error,
                "rebuttal": parsed.rebuttal,
                "voided": ",".join(f"{n}:{w}" for n, w in parsed.voided.items()) or None,
                "n_voided": len(parsed.voided),
                "passing_violations": parsed.passing_violations,
                "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"],
                "cost": row["cost"],
            }  # fmt: skip
            # How many quoted items carried a value that needed a quote, or a quote.
            rec["n_quoted"] = 0
            if parsed.valid:
                obj = dp.parse_content(row["text"])
                rec["n_quoted"] = sum(
                    (obj[n]["value"] not in dp.NO_QUOTE) or bool(str(obj[n].get("quote") or "").strip())
                    for n in dp.QUOTED_ITEMS
                )
            for n in dp.ALL_ITEMS:
                rec[n] = parsed.values[n]
            rec["index_all"] = dp.call_index(parsed.values, parsed.rebuttal) if parsed.valid else None
            out.append(rec)
    return pd.DataFrame(out)


def none_if_na(v: object) -> object:
    return None if v is None or (not isinstance(v, str | bool) and pd.isna(v)) else v


def with_kept_index(calls: pd.DataFrame, kept: tuple[str, ...]) -> pd.DataFrame:
    calls = calls.copy()
    calls["index"] = [
        dp.call_index({n: none_if_na(r[n]) for n in dp.ALL_ITEMS}, none_if_na(r["rebuttal"]), kept)
        if none_if_na(r["error"]) is None else None
        for r in calls.to_dict("records")
    ]
    return calls


def pair_table(calls: pd.DataFrame, models: list[str]) -> pd.DataFrame:
    """The `depiction_pairs` view in Python (spec § 3.6): one row per
    (article, entity, condition, replicate)."""
    keys = ["article_id", "entity_id", "condition", "replicate"]
    rows = []
    for k, g in calls[calls["model"].isin(models)].groupby(keys, sort=True):
        row = dict(zip(keys, k, strict=True))
        valid = g[g["error"].isna()]
        by = {m: r for m, r in zip(valid["model"], valid.to_dict("records"), strict=True)}
        for m in models:
            v = by.get(m, {}).get("index")
            row[f"index_{m}"] = None if v is None or pd.isna(v) else float(v)
            v = by.get(m, {}).get("index_all")
            row[f"index_all_{m}"] = None if v is None or pd.isna(v) else float(v)
        row.update(dp.aggregate_index([row[f"index_{m}"] for m in models]))
        a = dp.aggregate_index([row[f"index_all_{m}"] for m in models])
        row["index_all"], row["index_all_mean"] = a["index"], a["index_mean"]
        row.update(dp.aggregate_overall([by[m]["overall"] for m in by]))
        for n in dp.ALL_ITEMS:
            if n == "overall":
                continue
            row[f"maj_{n}"] = dp.majority([none_if_na(by[m][n]) for m in by])
        row["n_valid"] = len(by)
        leak = valid["leak_count"].dropna()  # as the view: valid calls only
        row["leak_count"] = int(leak.max()) if len(leak) else None
        for c in ("vote_id", "language", "medium_code", "role", "kind", "camp", "mentions", "pair"):
            row[c] = g[c].iloc[0]
        rows.append(row)
    return pd.DataFrame(rows)


# ----------------------------------------------------------------- alpha ----


def alpha(matrix: np.ndarray, level: str, domain: list | None = None) -> float:
    """Krippendorff's alpha; NaN when fewer than two coded units."""
    m = np.asarray(matrix, dtype=float)
    if (np.sum(~np.isnan(m), axis=0) >= 2).sum() < 2:
        return float("nan")
    kw = {"value_domain": domain} if domain is not None else {}
    try:
        return float(krippendorff.alpha(reliability_data=m, level_of_measurement=level, **kw))
    except (ValueError, ZeroDivisionError):
        return float("nan")


def model_matrix(calls: pd.DataFrame, column: str, models: list[str], encode=None) -> np.ndarray:
    """Models x units (article, entity), values encoded, NaN where absent."""
    c = calls[calls["error"].isna()].copy()
    c["v"] = c[column].map(encode) if encode else c[column]
    c["v"] = pd.to_numeric(c["v"], errors="coerce")
    # One unit per pair. A two-level column index with dropna=False would cross
    # every article with every entity (millions of empty units).
    c["unit"] = c["article_id"] + "|" + c["entity_id"]
    m = c.pivot_table(index="model", columns="unit", values="v", aggfunc="first", dropna=False)
    return m.reindex(models).to_numpy(dtype=float)


def boot_alpha(m: np.ndarray, level: str, rng: np.random.Generator, n: int = 200,
               domain: list | None = None) -> list[float]:  # fmt: skip
    keep = np.sum(~np.isnan(m), axis=0) >= 2
    m = m[:, keep]
    if m.shape[1] < 10:
        return [float("nan"), float("nan")]
    stats = [alpha(m[:, rng.integers(0, m.shape[1], m.shape[1])], level, domain) for _ in range(n)]
    return [float(np.nanpercentile(stats, 2.5)), float(np.nanpercentile(stats, 97.5))]


def item_encoders() -> dict[str, tuple[str, object, list | None]]:
    out = {}
    for n in NOMINAL_ITEMS:
        values = {"prominence": dp.PROMINENCE, "voice": dp.VOICE, "others": dp.OTHERS,
                  "position": dp.POSITION}[n]  # fmt: skip
        code = {v: i for i, v in enumerate(values)}
        out[n] = ("nominal", lambda x, c=code: c.get(x, np.nan), None)
    for n in ORDINAL_ITEMS:
        out[n] = ("ordinal", lambda x: ORDINAL_VALUE.get(x, np.nan), [-1, 0, 1])
    out["overall"] = ("ordinal", lambda x: np.nan if x in (None, dp.NA) else int(x),
                      [-2, -1, 0, 1, 2])  # fmt: skip
    return out


def item_alphas(calls: pd.DataFrame, models: list[str]) -> dict:
    """Per item and language: alpha on the item (spec level) and, for the
    ordinal items, alpha on presence (`none` vs a value, nominal)."""
    out: dict = {}
    for n, (level, enc, domain) in item_encoders().items():
        out[n] = {"level": level}
        for lang in ("de", "fr"):
            c = calls[calls["language"] == lang]
            out[n][lang] = alpha(model_matrix(c, n, models, enc), level, domain)
            if n in ORDINAL_ITEMS:
                pres = model_matrix(c, n, models, lambda x: np.nan if x is None else float(x != "none"))
                out[n][f"{lang}_presence"] = alpha(pres, "nominal")
    return out


def kept_items(item_alpha: dict) -> tuple[str, ...]:
    """An index item stays when its alpha reaches the bar in de and in fr (§ 3.6)."""
    return tuple(n for n in dp.INDEX_ITEMS
                 if all(item_alpha[n][lang] >= ALPHA_USE for lang in ("de", "fr")))  # fmt: skip


# ----------------------------------------------------------------- phases ----


def fixture_answer_matches(values: dict, rebuttal: bool | None, expected: dict) -> dict[str, bool]:
    out = {}
    for item, want in expected.items():
        got = rebuttal if item == "rebuttal" else values.get(item)
        out[item] = got == want
    return out


async def phase_inputs(state: dict, dry_run: bool) -> None:
    inputs = Inputs(check=True)
    n_spans = check_spans(inputs.pairs, inputs.texts)
    inputs.frame.to_parquet(INPUTS, index=False)
    samples = draw_samples(inputs.frame)
    f = inputs.frame
    leaks = [inputs.prompt(k, "masked")[1] for k in range(len(inputs.pairs))]
    state["inputs"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "pairs": len(f),
        "by_language": f["language"].value_counts().to_dict(),
        "articles": int(f["article_id"].nunique()),
        "spans_checked": n_spans,
        "parquet_sha256_checked": inputs.checked,
        "codebook_sha": CODEBOOK_SHA,
        "prompt_sha": dp.PROMPT_SHA,
        "camps": f["camp"].value_counts().to_dict(),
        "parties": int(f["is_party"].sum()),
        "pairs_with_leak": int(sum(x > 0 for x in leaks)),
        "samples": {k: len(v) for k, v in samples.items()},
    }
    state["samples"] = samples
    print(json.dumps({k: v for k, v in state["inputs"].items() if k != "parquet_sha256_checked"},
                     indent=1))  # fmt: skip

    # The ZDR endpoint list, and one call per model on invented case 1.
    async with httpx.AsyncClient(timeout=60) as client:
        zdr = (await client.get(ZDR_URL)).json().get("data", [])
    by_model: dict[str, list[str]] = {}
    for e in zdr:
        mid = e.get("model_id") or e.get("model") or e.get("id") or ""
        by_model.setdefault(mid, []).append(e.get("provider_name") or e.get("name") or "?")
    endpoints = {}
    for slot, cfg in {**dp.MODELS, **dp.STANDIN}.items():
        hits = {m: p for m, p in by_model.items() if m == cfg["id"] or m.startswith(cfg["id"])}
        endpoints[slot] = {"model": cfg["id"], "zdr_endpoints": hits}
    case = json.loads(FIXTURES.read_text())["cases"][0]
    budget = er.Budget(BUDGET_USD, er.spent_so_far(WORK))
    models = make_models(state, budget)
    user = dp.USER_TEMPLATE.format(proposal_title=case["proposal_title"], target="Person A",
                                   kind=case["kind"], spellings_line="", text=case["text"])  # fmt: skip
    try:
        for slot, m in models.items():
            key = dp.call_key(case["id"], "fixture", m.name, "masked", 0, CODEBOOK_SHA, dp.PROMPT_SHA)
            try:
                r = await m.ask(CODEBOOK, user, schema=dp.RESPONSE_SCHEMA, max_tokens=dp.MAX_TOKENS, key=key)
            except RuntimeError as e:
                endpoints[slot]["call"] = {"error": str(e)}
                continue
            row = m.rows[key]
            parsed = dp.validate(r.text, case["text"])
            endpoints[slot]["call"] = {
                "valid": parsed.valid, "error": parsed.error, "provider": row.get("provider"),
                "served_model": row.get("served_model"), "input_tokens": r.input_tokens,
                "output_tokens": r.output_tokens, "cost": r.cost, "finished": r.finished,
            }  # fmt: skip
    finally:
        for m in models.values():
            await m.close()
    state["endpoints"] = {"at": datetime.now(UTC).isoformat(timespec="seconds"), **endpoints}
    print(json.dumps(endpoints, indent=1, default=str))

    if dry_run:
        out = WORK / "dryrun"
        out.mkdir(exist_ok=True)
        de = next(k for k in samples["pilot"] if inputs.pairs[k].language == "de")
        fr = next(k for k in samples["pilot"] if inputs.pairs[k].language == "fr")
        for name, k, cond in (("masked_de", de, "masked"), ("masked_fr", fr, "masked"),
                              ("unmasked_de", de, "unmasked")):  # fmt: skip
            user, leak = inputs.prompt(k, cond)
            (out / f"{name}.txt").write_text(f"=== SYSTEM ===\n{CODEBOOK}\n=== USER ===\n{user}\n")
        print(f"dry run: 3 prompts in {out.relative_to(REPO_ROOT)} (gitignored, not for commit)")


async def phase_fixtures(state: dict, dry_run: bool) -> None:
    cases = json.loads(FIXTURES.read_text())["cases"]
    budget = er.Budget(BUDGET_USD, er.spent_so_far(WORK))
    models = make_models(state, budget)
    result: dict = {}
    try:
        for slot, m in models.items():
            matched = total = 0
            per_case = {}
            for c in cases:
                target = dp.MASKS[(c["kind"], c["language"])]
                user = dp.USER_TEMPLATE.format(proposal_title=c["proposal_title"], target=target,
                                               kind=c["kind"], spellings_line="", text=c["text"])  # fmt: skip
                key = dp.call_key(c["id"], "fixture", m.name, "masked", 0, CODEBOOK_SHA, dp.PROMPT_SHA)
                r = await m.ask(CODEBOOK, user, schema=dp.RESPONSE_SCHEMA,
                                max_tokens=dp.MAX_TOKENS, key=key)  # fmt: skip
                parsed = dp.validate(r.text, c["text"])
                hits = fixture_answer_matches(parsed.values, parsed.rebuttal, c["expected"])
                matched += sum(hits.values())
                total += len(hits)
                per_case[c["id"]] = {"valid": parsed.valid, "error": parsed.error,
                                     "voided": parsed.voided,
                                     "missed": {i: parsed.rebuttal if i == "rebuttal" else parsed.values.get(i)
                                                for i, ok in hits.items() if not ok}}  # fmt: skip
            result[slot] = {"matched": matched, "total": total, "share": matched / total,
                            "pass": matched / total >= FIXTURE_MATCH_MIN, "cases": per_case}  # fmt: skip
    finally:
        for m in models.values():
            await m.close()
    state["fixtures"] = {"at": datetime.now(UTC).isoformat(timespec="seconds"),
                         "bar": FIXTURE_MATCH_MIN, "models": result}  # fmt: skip
    for slot, r in result.items():
        print(f"{slot}: {r['matched']}/{r['total']} = {r['share']:.1%} -> "
              f"{'PASS' if r['pass'] else 'FAIL'}")  # fmt: skip
        for cid, c in r["cases"].items():
            if c["missed"] or not c["valid"] or c["voided"]:
                print(f"   {cid}: missed {c['missed']} voided {c['voided']} error {c['error']}")


def health(calls: pd.DataFrame) -> dict:
    out = {}
    for m, g in calls.groupby("model"):
        valid = g[g["error"].isna()]
        quoted = int(valid["n_quoted"].sum())
        voided = int(valid["n_voided"].sum())
        void_by_item = Counter(x.split(":")[0] for v in valid["voided"].dropna() for x in v.split(","))
        out[m] = {
            "calls": len(g),
            "invalid": int(g["error"].notna().sum()),
            "invalid_rate": float(g["error"].notna().mean()),
            "errors": Counter(str(e).split(":")[0] for e in g["error"].dropna()).most_common(6),
            "voided_items": voided,
            "items_needing_quote": quoted,
            "voided_rate": voided / quoted if quoted else float("nan"),
            "voided_by_item": dict(void_by_item),
            "passing_share": float((valid["prominence"] == "passing").mean()) if len(valid) else None,
            "passing_violations": int(valid["passing_violations"].sum()),
            "index_null_share_nonpassing": float(valid.loc[valid["prominence"] != "passing", "index_all"]
                                                 .isna().mean()) if len(valid) else None,
            "values": {n: valid[n].value_counts(dropna=False).to_dict() for n in dp.ALL_ITEMS},
            "input_tokens_mean": float(g["input_tokens"].mean()),
            "output_tokens_mean": float(g["output_tokens"].mean()),
            "cost": float(g["cost"].sum()),
            "cost_per_call": float(g["cost"].mean()),
            "providers": g["provider"].value_counts().to_dict(),
            "served_models": g["served_model"].value_counts().to_dict(),
        }  # fmt: skip
    return out


async def phase_pilot(state: dict, dry_run: bool) -> None:
    inputs = Inputs()
    plan = [(k, "masked", 0) for k in state["samples"]["pilot"]]
    run = await run_calls(state, inputs, plan, "pilot")
    calls = parse_calls(state, inputs, plan)
    models = list(slots(state))
    h = health(calls)
    a = {lang: alpha(model_matrix(calls[calls["language"] == lang], "index_all", models), "interval")
         for lang in ("de", "fr")}  # fmt: skip
    n_planned = {"masked": len(inputs.pairs), "unmasked": N_UNMASKED, "replicates": N_REPLICATES}
    proj = {}
    for m in models:
        per_call = h[m]["cost_per_call"]
        proj[m] = {"cost_per_call": per_call, "projected_usd": per_call * sum(n_planned.values()),
                   "input_tokens_mean": h[m]["input_tokens_mean"],
                   "output_tokens_mean": h[m]["output_tokens_mean"]}  # fmt: skip
    total = sum(p["projected_usd"] for p in proj.values())
    gate = {
        m: {"invalid_rate": h[m]["invalid_rate"], "voided_rate": h[m]["voided_rate"],
            "pass": h[m]["invalid_rate"] <= INVALID_MAX and h[m]["voided_rate"] <= VOIDED_MAX}
        for m in models
    }  # fmt: skip
    state["pilot"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"), "run": run,
        "pairs": len(plan), "calls": len(calls), "health": h, "alpha_index_all": a,
        "gate": gate, "pass": all(g["pass"] for g in gate.values()),
        "projection": proj, "projected_total_usd": total,
        "calls_planned": {k: v * len(models) for k, v in n_planned.items()},
    }  # fmt: skip
    print(json.dumps({"gate": gate, "alpha_index_all": a, "projection": proj,
                      "projected_total_usd": total}, indent=1, default=str))  # fmt: skip
    for m in models:
        print(f"{m}: errors {h[m]['errors']}, voided by item {h[m]['voided_by_item']}, "
              f"passing {h[m]['passing_share']:.0%}")  # fmt: skip


async def phase_run(state: dict, name: str) -> None:
    inputs = Inputs()
    plan = all_plans(state, inputs)[name]
    run = await run_calls(state, inputs, plan, name)
    calls = parse_calls(state, inputs, plan)
    h = health(calls)
    answered = calls.groupby("model").size().to_dict()
    state.setdefault("runs", {})[name] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"), **run,
        "answered": answered, "missing": {m: len(plan) - n for m, n in answered.items()},
        "invalid_rate": {m: h[m]["invalid_rate"] for m in h},
        "voided_rate": {m: h[m]["voided_rate"] for m in h},
        "errors": {m: h[m]["errors"] for m in h},
    }  # fmt: skip
    print(json.dumps(state["runs"][name], indent=1, default=str))


async def phase_masked(state: dict, dry_run: bool) -> None:
    await phase_run(state, "masked")


async def phase_unmasked(state: dict, dry_run: bool) -> None:
    await phase_run(state, "unmasked")


async def phase_replicates(state: dict, dry_run: bool) -> None:
    await phase_run(state, "replicates")


def build_tables(state: dict) -> tuple[pd.DataFrame, pd.DataFrame, dict, tuple[str, ...]]:
    """Parsed calls and pair table of the whole run, items kept by the § 3.6 rule."""
    inputs = Inputs()
    calls = parse_calls(state, inputs)
    models = list(slots(state))
    main = calls[(calls["condition"] == "masked") & (calls["replicate"] == 0)]
    ia = item_alphas(main, models)
    kept = kept_items(ia)
    calls = with_kept_index(calls, kept)
    pairs = pair_table(calls, models)
    calls.to_parquet(CALLS, index=False)
    pairs.to_parquet(PAIRS, index=False)
    return calls, pairs, ia, kept


# ------------------------------------------------------------------ store ----

CALL_COLS = ["key", "article_id", "entity_id", "vote_id", "model", "model_id", "served_model",
             "provider", "condition", "replicate", "codebook_sha", "prompt_sha", "prominence",
             "voice", "journalist", "others", "rebuttal", "outcome", "competence", "integrity",
             "headline_frame", "position", "overall", "index_all", "index", "leak_count",
             "n_voided", "voided", "error", "input_tokens", "output_tokens", "cost"]  # fmt: skip
PAIR_COLS = ["article_id", "entity_id", "condition", "replicate", "index", "index_mean",
             "n_index", "index_all", "overall", "overall_is_na", "n_overall", "leak_count",
             "maj_prominence", "maj_voice", "maj_journalist", "maj_others", "maj_outcome",
             "maj_competence", "maj_integrity", "maj_headline_frame", "maj_position"]  # fmt: skip


def clean(v: object) -> object:
    if hasattr(v, "item") and not isinstance(v, str):
        v = v.item()
    if isinstance(v, float) and np.isnan(v):
        return None
    if v is pd.NA or v is None:
        return None
    return v


def norm(rows: list[dict], keys: list[str], cols: list[str]) -> dict:
    def r9(x):
        x = clean(x)
        return round(float(x), 9) if isinstance(x, float) else x

    return {tuple(clean(r[k]) for k in keys): tuple(r9(r.get(c)) for c in cols) for r in rows}


def phase_store(state: dict, dry_run: bool) -> None:
    from mediapos.remote_inputs import client

    ner = ner_script()
    calls, pairs, ia, kept = build_tables(state)
    calls = calls.copy()
    calls["replicate"] = calls["replicate"].astype(int)
    payload = [{c: clean(v) for c, v in zip(CALL_COLS, row, strict=True)}
               for row in calls[CALL_COLS].itertuples(index=False)]  # fmt: skip
    for p in payload:
        for c in ("leak_count", "n_voided", "input_tokens", "output_tokens", "replicate"):
            if p[c] is not None:
                p[c] = int(p[c])
    sb = client()
    for k in range(0, len(payload), PAGE):
        sb.table("depiction_calls").upsert(payload[k : k + PAGE]).execute()
        if k // PAGE % 10 == 0:
            print(f"upserted {min(k + PAGE, len(payload)):,}/{len(payload):,}", flush=True)
    remote = ner.read_all(sb, "depiction_calls", ",".join(CALL_COLS))
    local_n = norm(payload, ["key"], CALL_COLS)
    back_n = norm(remote, ["key"], CALL_COLS)
    calls_rb = {"local": len(local_n), "remote": len(back_n), "identical": local_n == back_n,
                "missing_remote": len(set(local_n) - set(back_n)),
                "extra_remote": len(set(back_n) - set(local_n)),
                "differing": sum(local_n[k] != back_n[k] for k in set(local_n) & set(back_n))}  # fmt: skip
    view = ner.read_all(sb, "depiction_pairs", ",".join(PAIR_COLS))
    # The view only has pairs with at least one valid call.
    lp = norm(pairs[pairs["n_valid"] > 0].to_dict("records"), PAIR_COLS[:4], PAIR_COLS[4:])
    vp = norm(view, PAIR_COLS[:4], PAIR_COLS[4:])
    diff_cols = Counter()
    for k in set(lp) & set(vp):
        for c, a, b in zip(PAIR_COLS[4:], lp[k], vp[k], strict=True):
            if a != b and not (isinstance(a, float) and isinstance(b, float) and abs(a - b) < 1e-9):
                diff_cols[c] += 1
    pairs_rb = {"python": len(lp), "view": len(vp), "missing_view": len(set(lp) - set(vp)),
                "extra_view": len(set(vp) - set(lp)), "differing_by_column": dict(diff_cols),
                "identical": not diff_cols and set(lp) == set(vp)}  # fmt: skip
    state["store"] = {"at": datetime.now(UTC).isoformat(timespec="seconds"), "migration": MIGRATION,
                      "items_kept": list(kept), "calls": calls_rb, "pairs_view": pairs_rb}  # fmt: skip
    print(json.dumps(state["store"], indent=1))
    if not (calls_rb["identical"] and pairs_rb["identical"]):
        save_state(state)
        raise SystemExit("Supabase rows or the view differ from the local tables")


# ----------------------------------------------------------------- checks ----


def fe_regression(both: pd.DataFrame) -> dict:
    """index ~ masked + entity FE + outlet FE, SE clustered by pair (as v1)."""
    rows = []
    for r in both.itertuples():
        rows.append((r.pair_id, r.entity_id, r.medium_code, 0, r.u_index))
        rows.append((r.pair_id, r.entity_id, r.medium_code, 1, r.m_index))
    d = pd.DataFrame(rows, columns=["pair", "entity", "outlet", "masked", "y"])
    x = pd.concat([pd.Series(1.0, index=d.index, name="const"), d["masked"].astype(float),
                   pd.get_dummies(d["entity"], prefix="e", drop_first=True, dtype=float),
                   pd.get_dummies(d["outlet"], prefix="o", drop_first=True, dtype=float)],
                  axis=1).to_numpy()  # fmt: skip
    y = d["y"].to_numpy(dtype=float)
    xtx_inv = np.linalg.pinv(x.T @ x)
    beta = xtx_inv @ x.T @ y
    resid = y - x @ beta
    groups = d["pair"].to_numpy()
    order = np.argsort(groups, kind="stable")
    meat = np.zeros((x.shape[1], x.shape[1]))
    gs, starts = np.unique(groups[order], return_index=True)
    bounds = list(starts) + [len(order)]
    for a, b in zip(bounds[:-1], bounds[1:], strict=True):
        idx = order[a:b]
        s = x[idx].T @ resid[idx]
        meat += np.outer(s, s)
    n, k, g_n = len(y), np.linalg.matrix_rank(x), len(gs)
    cov = g_n / (g_n - 1) * (n - 1) / (n - k) * xtx_inv @ meat @ xtx_inv
    b, se = float(beta[1]), float(np.sqrt(cov[1, 1]))
    return {"beta_masked": b, "se": se, "ci95": [b - 1.96 * se, b + 1.96 * se],
            "n_obs": int(n), "n_pairs": int(g_n)}  # fmt: skip


def boot_ci(x: np.ndarray, rng: np.random.Generator, level: float = 0.95) -> list[float]:
    if len(x) < 2:
        return [float("nan"), float("nan")]
    means = rng.choice(x, size=(N_BOOT, len(x)), replace=True).mean(axis=1)
    q = (1 - level) / 2 * 100
    return [float(np.percentile(means, q)), float(np.percentile(means, 100 - q))]


def outlet_camp(pairs: pd.DataFrame, rng: np.random.Generator, column: str = "index") -> list[dict]:
    """Outlet x camp, within a language: the outlet's mean (one article once)
    minus the all-outlet mean, 90 % bootstrap interval over articles."""
    rows = []
    p = pairs.dropna(subset=[column])
    p = p[p["camp"].isin(["yes", "no"])]
    for (lang, camp), g in p.groupby(["language", "camp"]):
        art = g.groupby(["medium_code", "article_id"])[column].mean().reset_index()
        for outlet, h in art.groupby("medium_code"):
            rest = art[art["medium_code"] != outlet][column].to_numpy()
            x = h[column].to_numpy()
            ref = art[column].to_numpy()
            row = {"language": lang, "camp": camp, "outlet": outlet, "articles": len(x),
                   "mean": float(x.mean()), "all_mean": float(ref.mean()),
                   "diff": float(x.mean() - ref.mean())}  # fmt: skip
            if len(x) >= 3 and len(rest) >= 3:
                bx = rng.choice(x, size=(N_BOOT, len(x))).mean(axis=1)
                br = rng.choice(rest, size=(N_BOOT, len(rest))).mean(axis=1)
                # all-outlet mean = weighted mix of this outlet and the rest
                ball = (bx * len(x) + br * len(rest)) / (len(x) + len(rest))
                d = bx - ball
                row["ci90"] = [float(np.percentile(d, 5)), float(np.percentile(d, 95))]
            rows.append(row)
    return rows


def phase_checks(state: dict, dry_run: bool) -> None:
    rng = np.random.default_rng(SEED)
    calls, pairs, ia, kept = build_tables(state)
    models = list(slots(state))
    main = calls[(calls["condition"] == "masked") & (calls["replicate"] == 0)]
    main_pairs = pairs[(pairs["condition"] == "masked") & (pairs["replicate"] == 0)]
    rep = {}

    # Gate: alpha on the index, per language; kept items and all items.
    gate = {}
    for lang in ("de", "fr"):
        c = main[main["language"] == lang]
        mk = model_matrix(c, "index", models)
        ma = model_matrix(c, "index_all", models)
        gate[lang] = {
            "alpha_index": alpha(mk, "interval"),
            "alpha_index_ci95": boot_alpha(mk, "interval", rng),
            "alpha_index_all_items": alpha(ma, "interval"),
            "alpha_index_all_items_ci95": boot_alpha(ma, "interval", rng),
            "units_with_2plus": int((np.sum(~np.isnan(mk), axis=0) >= 2).sum()),
            "pairs": int(c[["article_id", "entity_id"]].drop_duplicates().shape[0]),
        }
        a = gate[lang]["alpha_index"]
        gate[lang]["verdict"] = ("reliable" if a >= ALPHA_RELIABLE else
                                 "usable" if a >= ALPHA_USE else "fail")  # fmt: skip
    rep["gate"] = {"bar_use": ALPHA_USE, "bar_reliable": ALPHA_RELIABLE, "items_kept": list(kept),
                   "items_dropped": [n for n in dp.INDEX_ITEMS if n not in kept],
                   "by_language": gate,
                   "pass": all(gate[x]["alpha_index"] >= ALPHA_USE for x in ("de", "fr"))}  # fmt: skip
    rep["item_alpha"] = ia
    # Pairwise model agreement on the index, for the reader.
    pw = {}
    for lang in ("de", "fr"):
        c = main[main["language"] == lang]
        m = model_matrix(c, "index", models)
        for i in range(len(models)):
            for j in range(i + 1, len(models)):
                pw[f"{lang}:{models[i]}-{models[j]}"] = alpha(m[[i, j]], "interval")
    rep["alpha_index_pairwise"] = pw

    # Name effect on the unmasked sample.
    m0 = main_pairs.set_index(["article_id", "entity_id"])
    u = pairs[pairs["condition"] == "unmasked"].set_index(["article_id", "entity_id"])
    both = u[["index", "medium_code", "camp", "language"]].rename(columns={"index": "u_index"}).join(
        m0[["index"]].rename(columns={"index": "m_index"}), how="inner").dropna(subset=["u_index", "m_index"])
    both = both.reset_index()
    both["pair_id"] = both["article_id"] + "|" + both["entity_id"]
    both["delta"] = both["u_index"] - both["m_index"]
    by_camp = {}
    for camp, g in both.groupby("camp"):
        x = g["delta"].to_numpy()
        by_camp[camp] = {"n": len(x), "mean": float(x.mean()), "ci95": boot_ci(x, rng)}
    um = calls[calls["condition"] == "unmasked"]
    rep["name_effect"] = {
        "sample_pairs": int(u.shape[0]),
        "pairs_with_both": len(both),
        "share_index_changes": float((both["delta"].abs() > 1e-12).mean()) if len(both) else None,
        "delta_mean": float(both["delta"].mean()), "delta_sd": float(both["delta"].std()),
        "regression": fe_regression(both) if len(both) > 10 else None,
        "by_camp": by_camp,
        "by_language": {lang: {"n": len(g), "mean": float(g["delta"].mean()), "ci95": boot_ci(g["delta"].to_numpy(), rng)}
                        for lang, g in both.groupby("language")},
        "alpha_index_unmasked": {lang: alpha(model_matrix(um[um["language"] == lang], "index", models), "interval")
                                 for lang in ("de", "fr")},
    }  # fmt: skip

    # Leakage.
    lk = main_pairs["leak_count"].fillna(0)
    leak_share = float((lk > 0).mean())
    rep["leakage"] = {"share_pairs_leak": leak_share, "pairs_leak": int((lk > 0).sum()),
                      "share_calls_leak": float((main["leak_count"].fillna(0) > 0).mean()),
                      "by_language": main_pairs.assign(l=lk > 0).groupby("language")["l"].mean().to_dict(),
                      "bar": LEAK_MAX, "both_ways": leak_share > LEAK_MAX}  # fmt: skip

    # External check: organisations with a yes/no recommendation.
    inp = pd.read_parquet(INPUTS)
    rec = inp.set_index(["article_id", "entity_id"])[["recommendation", "kind"]]
    mp = main_pairs.join(rec, on=["article_id", "entity_id"], rsuffix="_r")
    ext = mp[(mp["kind_r"] == "organization") & mp["recommendation"].isin(["yes", "no"])]
    stated = ext[ext["maj_position"].isin(["yes", "no", "mixed"])]
    agree = (stated["maj_position"] == stated["recommendation"])
    rep["external_position"] = {
        "org_pairs_with_recommendation": len(ext),
        "with_stated_majority_position": len(stated),
        "unstated_or_split": int(len(ext) - len(stated)),
        "agreement": float(agree.mean()) if len(stated) else None,
        "by_language": {lang: {"n": int(len(g)), "agreement": float((g["maj_position"] == g["recommendation"]).mean())}
                        for lang, g in stated.groupby("language")},
        "confusion": pd.crosstab(stated["recommendation"], stated["maj_position"]).to_dict(),
        "bar": EXTERNAL_MIN, "pass": bool(len(stated) and agree.mean() >= EXTERNAL_MIN),
    }  # fmt: skip

    # Stability: replicate 0 vs 1 per model.
    r1 = calls[(calls["condition"] == "masked") & (calls["replicate"] == 1)]
    stab = {}
    inter = min(gate[x]["alpha_index"] for x in ("de", "fr"))
    for m in models:
        a = main[main["model"] == m].set_index(["article_id", "entity_id"])["index"]
        b = r1[(r1["model"] == m) & r1["error"].isna()].set_index(["article_id", "entity_id"])["index"]
        j = pd.concat([a.rename("r0"), b.rename("r1")], axis=1, join="inner")
        st = alpha(j[["r0", "r1"]].to_numpy(dtype=float).T, "interval")
        both_idx = j.dropna()
        stab[m] = {"pairs": len(j), "alpha": st, "identical_share": float((both_idx["r0"] == both_idx["r1"]).mean()) if len(both_idx) else None,
                   "flag_below_inter_model": bool(st < inter)}  # fmt: skip
    rep["stability"] = stab

    # Overall, and instrument health.
    rep["overall_alpha"] = {lang: alpha(model_matrix(main[main["language"] == lang], "overall", models,
                                                     item_encoders()["overall"][1]), "ordinal", [-2, -1, 0, 1, 2])
                            for lang in ("de", "fr")}  # fmt: skip
    rep["overall_alpha_v1_masked"] = 0.561
    h = health(calls)
    rep["health"] = {m: {k: v for k, v in x.items() if k != "values"} for m, x in h.items()}
    rep["health_values"] = {m: x["values"] for m, x in h.items()}
    rep["health_excluded"] = [m for m, x in h.items() if x["invalid_rate"] > INVALID_MAX]

    # Outlet x camp (pooled over votes, per language), and without leaked pairs.
    rep["outlet_camp"] = outlet_camp(main_pairs, rng)
    rep["outlet_camp_no_leak"] = outlet_camp(main_pairs[lk == 0], rng)
    # The index with all six items (no agreement selection), shown alongside (§ 3.6).
    rep["outlet_camp_all_items"] = outlet_camp(main_pairs, rng, column="index_all")
    allm = main_pairs.set_index(["article_id", "entity_id"])["index_all"]
    alu = pairs[pairs["condition"] == "unmasked"].set_index(["article_id", "entity_id"])
    ba = alu[["index_all", "medium_code", "camp"]].rename(columns={"index_all": "u_index"}).join(
        allm.rename("m_index"), how="inner").dropna(subset=["u_index", "m_index"]).reset_index()
    ba["pair_id"] = ba["article_id"] + "|" + ba["entity_id"]
    ba["delta"] = ba["u_index"] - ba["m_index"]
    rep["name_effect_all_items"] = {
        "pairs_with_both": len(ba),
        "share_index_changes": float((ba["delta"].abs() > 1e-12).mean()) if len(ba) else None,
        "delta_mean": float(ba["delta"].mean()),
        "regression": fe_regression(ba) if len(ba) > 10 else None,
        "by_camp": {c: {"n": len(g), "mean": float(g["delta"].mean()), "ci95": boot_ci(g["delta"].to_numpy(), rng)}
                    for c, g in ba.groupby("camp")},
    }  # fmt: skip
    rep["coverage"] = {lang: {"pairs": int(len(g)), "index": int(g["index"].notna().sum()),
                              "index_all": int(g["index_all"].notna().sum()),
                              "majority_passing": int((g["maj_prominence"] == "passing").sum())}
                       for lang, g in main_pairs.groupby("language")}  # fmt: skip
    # Item profiles by outlet and camp (shares of pairs with a majority value).
    prof = []
    mp2 = main_pairs[main_pairs["camp"].isin(["yes", "no"])]
    for (lang, outlet, camp, role), g in mp2.groupby(["language", "medium_code", "camp", "role"]):
        prof.append({"language": lang, "outlet": outlet, "camp": camp, "role": role, "pairs": len(g),
                     "voice": float(g["maj_voice"].isin(["quoted", "interview"]).mean()),
                     "criticism": float(g["maj_others"].isin(["criticism", "both"]).mean()),
                     "journalist_judgement": float(g["maj_journalist"].isin(["-1", "1"]).mean()),
                     "index_mean": float(g["index"].mean())})  # fmt: skip
    rep["item_profiles"] = prof

    # Cost and runtime.
    rep["cost"] = {"total": float(calls["cost"].sum()), "by_model": calls.groupby("model")["cost"].sum().to_dict(),
                   "calls": len(calls),
                   "by_condition": {f"{c}:{r}": int(n) for (c, r), n in
                                    calls.groupby(["condition", "replicate"]).size().items()},
                   "all_calls_in_dir_usd": er.spent_so_far(WORK)}  # fmt: skip
    rep["runs"] = state.get("runs", {})
    rep["runtime_s"] = state.get("runtime", {})
    rep["codebook_sha"], rep["prompt_sha"] = CODEBOOK_SHA, dp.PROMPT_SHA
    rep["models"] = {m: slots(state)[m]["id"] for m in models}
    rep["git_commit"] = git_commit()
    rep["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    OUT.write_text(json.dumps(er.nan_to_none(rep), indent=2, ensure_ascii=False, default=str) + "\n")
    state["checks"] = {"gate": rep["gate"], "at": rep["at"]}
    print_report(rep)
    print(f"wrote {OUT.relative_to(REPO_ROOT)}")


def print_report(rep: dict) -> None:
    g = rep["gate"]
    print("\n== Gate: Krippendorff alpha (interval), masked index, per language")
    print(f"   items kept: {g['items_kept']}  dropped: {g['items_dropped']}")
    for lang, x in g["by_language"].items():
        print(f"   {lang}: alpha {x['alpha_index']:.3f} {x['alpha_index_ci95']} "
              f"(all items {x['alpha_index_all_items']:.3f}) on {x['units_with_2plus']:,} pairs -> {x['verdict']}")  # fmt: skip
    print(f"   GATE {'PASS' if g['pass'] else 'FAIL'}")
    print("\n== Item alpha (de / fr; ordinal items: presence alpha in brackets)")
    for n, x in rep["item_alpha"].items():
        extra = f" [{x.get('de_presence', float('nan')):.3f} / {x.get('fr_presence', float('nan')):.3f}]" if "de_presence" in x else ""
        print(f"   {n:15s} {x['level']:8s} {x['de']:.3f} / {x['fr']:.3f}{extra}")
    print(f"\n== overall alpha: {rep['overall_alpha']} (v1 masked {rep['overall_alpha_v1_masked']})")
    ne = rep["name_effect"]
    print(f"\n== Name effect: {ne['pairs_with_both']} pairs, index changes in {ne['share_index_changes'] or float('nan'):.1%}, "
          f"delta mean {ne['delta_mean']:+.3f}; regression {ne['regression']}")  # fmt: skip
    print(f"   by camp: {ne['by_camp']}")
    print(f"\n== Leakage: {rep['leakage']}")
    print(f"\n== External position check: {rep['external_position']}")
    print(f"\n== Stability: {rep['stability']}")
    print(f"\n== Health: { {m: (round(x['invalid_rate'], 4), round(x['voided_rate'], 4), round(x['passing_share'], 3)) for m, x in rep['health'].items()} }")
    print(f"\n== Cost: {rep['cost']}")


# ------------------------------------------------------------------- main ----

PHASES = {
    "inputs": phase_inputs,
    "fixtures": phase_fixtures,
    "pilot": phase_pilot,
    "masked": phase_masked,
    "unmasked": phase_unmasked,
    "replicates": phase_replicates,
    "store": phase_store,
    "checks": phase_checks,
}


def main() -> int:
    args = sys.argv[1:]
    dry_run = "--dry-run" in args
    args = [a for a in args if a != "--dry-run"]
    if len(args) != 1 or args[0] not in PHASES:
        print(f"usage: 23_depiction.py {{{'|'.join(PHASES)}}} [--dry-run]")
        return 2
    WORK.mkdir(parents=True, exist_ok=True)
    LOGS.mkdir(parents=True, exist_ok=True)
    name = args[0]
    state = load_state()
    t0 = time.monotonic()
    fn = PHASES[name]
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(fn(state, dry_run))
        else:
            fn(state, dry_run)
    except (er.BudgetExceededError, ExceptionGroup) as e:
        budget = e if isinstance(e, er.BudgetExceededError) else next(
            (x for x in e.exceptions if isinstance(x, er.BudgetExceededError)), None
        )
        if budget is None:
            raise
        print(f"BUDGET STOP: {budget}", flush=True)
        save_state(state)
        return 3
    state.setdefault("runtime", {})[name] = state.get("runtime", {}).get(name, 0) + round(time.monotonic() - t0)
    save_state(state)
    print(f"phase {name} done in {time.monotonic() - t0:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
