"""The six axes of each 2021 vote, coded by three LLMs, majority kept.

    .venv/bin/python -u scripts/28_vote_axes.py PHASE

Spec: docs/vote_stance_spec.md (§ 3, § 4.1). Codebook: docs/vote_stance_codebook.md,
Part A. The models never see the party recommendations: those are kept for
the external check (phase `checks` of 30_vote_stance_indices.py).

Phases:
- probe (P2): one call per model (the three slots and the stand-in), with
  structured output; a server that refuses `response_format` is asked again
  without it, and the answer's first JSON object is parsed. Recorded per
  model. A slot whose model does not answer is replaced by the stand-in.
- run (P3): 13 votes × 3 models; kept values and statuses written to
  data/out/vote_axes.csv and to Supabase `votes`.
- store: `vote_stance_models`, `vote_axis_calls` (with the models' reasons
  about the vote, no article text) and the `votes` columns, read back.

The runtime (state, bucket sync, models, run loop) is shared with
29_article_stance.py.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys

import pandas as pd

from mediapos import vote_stance as vs
from mediapos.config import DATA_OUT, REPO_ROOT


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / f"{name}.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # dataclasses look their module up there
    spec.loader.exec_module(mod)
    return mod


rt = _load("29_article_stance")

OUT_CSV = DATA_OUT / "vote_axes.csv"
PROBE_VOTE = "644"  # the CO2 Act: every axis question is non-trivial on it


def axes_job(state: dict, slot: str, vote: dict, key: str | None = None):
    model_id = rt.slot_config(state, slot)["model_id"]
    return rt.Job(
        key or vs.axes_key(vote["vote_id"], model_id),
        vs.CODEBOOK["axes_system"],
        vs.axes_prompt(vote),
        vs.AXES_SCHEMA,
        state.get("max_tokens_axes", vs.MAX_TOKENS_AXES),
    )


async def probe_one(state: dict, slot: str, vote: dict) -> dict:
    """One call with structured output; on a refusal of the schema, one without."""
    out = {}
    for structured in (True, False):
        state.setdefault("slots", {}).setdefault(slot, {})["structured"] = structured
        model = rt.make_model(state, slot)
        model_id = rt.slot_config(state, slot)["model_id"]
        key = vs.call_key(
            ["probe", vote["vote_id"], str(structured)],
            model_id,
            0,
            vs.AXES_CODEBOOK_SHA,
            vs.AXES_PROMPT_SHA,
        )
        job = axes_job(state, slot, vote, key)
        try:
            await model.ask(
                job.system,
                job.user,
                schema=job.schema,
                max_tokens=job.max_tokens,
                key=job.key,
            )
            row = model.rows[job.key]
            p = vs.validate_axes(row["text"], finished=row["finished"])
            out[f"structured_{structured}"] = {
                "answered": True,
                "valid": p.valid,
                "error": p.error,
                "served_model": row.get("served_model"),
                "finish_reason": row.get("finish_reason"),
                "input_tokens": row["input_tokens"],
                "output_tokens": row["output_tokens"],
                "reasoning_tokens": row.get("reasoning_tokens"),
                "latency_s": row.get("latency_s"),
                "values": p.values,
            }
        except RuntimeError as e:
            out[f"structured_{structured}"] = {
                "answered": False,
                "error": str(e)[:120],
                "retries": dict(model.retry_status),
            }
        finally:
            await model.close()
        if out[f"structured_{structured}"]["answered"]:
            break
    ok = out.get("structured_True", {}).get("answered", False)
    state["slots"][slot]["structured"] = ok
    out["structured_output_supported"] = ok
    out["answers"] = any(v.get("answered") for v in out.values() if isinstance(v, dict))
    return out


async def phase_probe(state: dict) -> None:
    _, votes, _ = rt.load_inputs()
    vote = votes.set_index("vote_id").loc[PROBE_VOTE].to_dict() | {
        "vote_id": PROBE_VOTE
    }
    slots = list(vs.MODELS) + list(vs.STANDIN)
    results = await asyncio.gather(*(probe_one(state, s, vote) for s in slots))
    probe = dict(zip(slots, results, strict=True))
    for slot, r in probe.items():
        print(
            f"[probe] {slot}: answers {r['answers']}, "
            f"structured {r['structured_output_supported']}, "
            + json.dumps(
                {
                    k: {
                        x: v.get(x)
                        for x in (
                            "valid",
                            "error",
                            "served_model",
                            "finish_reason",
                            "output_tokens",
                            "reasoning_tokens",
                            "latency_s",
                        )
                    }
                    for k, v in r.items()
                    if isinstance(v, dict)
                }
            ),
            flush=True,
        )
    standin = next(iter(vs.STANDIN))
    for slot in vs.MODELS:
        if not probe[slot]["answers"] and slot not in state.get("standin", {}):
            if not probe[standin]["answers"]:
                raise SystemExit(
                    f"{slot} does not answer and neither does the stand-in"
                )
            state.setdefault("standin", {})[slot] = standin
            state.setdefault("standin_reason", {})[slot] = "no answer at the probe (P2)"
            print(f"[probe] {slot} replaced by the stand-in {standin}", flush=True)
    state["probe"] = {
        "at": rt.now(),
        "vote": PROBE_VOTE,
        "models": probe,
        "active": rt.active_slots(state),
    }


def parse_axes(state: dict, votes: pd.DataFrame, slots: list[str]) -> pd.DataFrame:
    rows = []
    for slot in slots:
        cache = rt.cache_rows(state, slot)
        model_id = rt.slot_config(state, slot)["model_id"]
        for v in votes.to_dict("records"):
            key = vs.axes_key(v["vote_id"], model_id)
            r = cache.get(key)
            if r is None:
                continue
            p = vs.validate_axes(r["text"], finished=r["finished"])
            rows.append(
                {
                    "key": key,
                    "vote_id": v["vote_id"],
                    "model": slot,
                    "served_model": r.get("served_model"),
                    "replicate": 0,
                    "codebook_sha": vs.AXES_CODEBOOK_SHA,
                    "prompt_sha": vs.AXES_PROMPT_SHA,
                    **p.values,
                    "reasons": p.reasons or None,
                    "error": p.error,
                    "input_tokens": r.get("input_tokens"),
                    "output_tokens": r.get("output_tokens"),
                    "reasoning_tokens": r.get("reasoning_tokens"),
                    "latency_s": r.get("latency_s"),
                }
            )
    return pd.DataFrame(rows)


def kept_axes(
    calls: pd.DataFrame, votes: pd.DataFrame, slots: list[str]
) -> pd.DataFrame:
    """One row per vote: each model's value, the kept value and its status (§ 4.1)."""
    out = []
    for v in votes.sort_values(["date", "vote_id"]).to_dict("records"):
        c = calls[calls["vote_id"] == v["vote_id"]].set_index("model")
        row = {
            "vote_id": v["vote_id"],
            "date": str(v["date"]),
            "title_en": v["title_en"],
        }
        for axis in vs.AXES:
            values = [
                c.at[s, axis] if s in c.index and pd.notna(c.at[s, axis]) else None
                for s in slots
            ]
            kept, status = vs.majority_axis(values)
            for s, val in zip(slots, values, strict=True):
                row[f"{axis}_{s}"] = val
            row[axis] = kept
            row[f"{axis}_status"] = status
        out.append(row)
    return pd.DataFrame(out)


def votes_update(row: dict, slots: list[str], state: dict) -> dict:
    status = {}
    for axis in vs.AXES:
        status[axis] = {"status": row[f"{axis}_status"], "na": row[axis] == vs.NA}
    upd = {vs.DB_AXIS.get(a, a): vs.axis_number(row[a]) for a in vs.AXES}
    upd |= {
        "axes_status": status,
        "axes_codebook_sha": vs.AXES_CODEBOOK_SHA,
        "axes_models": [rt.slot_config(state, s)["model_id"] for s in slots],
        "axes_coded_at": state["axes"]["at"],
    }
    return upd


def write_votes(state: dict, table: pd.DataFrame, slots: list[str]) -> dict:
    from mediapos.remote_inputs import client

    sb = client()
    cols = [vs.DB_AXIS.get(a, a) for a in vs.AXES] + [
        "axes_status",
        "axes_codebook_sha",
        "axes_models",
    ]
    local = {}
    for row in table.to_dict("records"):
        upd = votes_update(row, slots, state)
        sb.table("votes").update(upd).eq("vote_id", row["vote_id"]).execute()
        local[row["vote_id"]] = tuple(json.dumps(upd[c], sort_keys=True) for c in cols)
    back = (
        sb.table("votes")
        .select("vote_id," + ",".join(cols))
        .in_("vote_id", list(local))
        .execute()
        .data
    )
    remote = {
        r["vote_id"]: tuple(json.dumps(r[c], sort_keys=True) for c in cols)
        for r in back
    }
    return {
        "rows": len(local),
        "identical": local == remote,
        "differing": sorted(k for k in local if local[k] != remote.get(k)),
    }


async def phase_run(state: dict) -> None:
    _, votes, _ = rt.load_inputs()
    slots = rt.active_slots(state)
    jobs = {s: [axes_job(state, s, v) for v in votes.to_dict("records")] for s in slots}
    run = await rt.run_jobs(state, jobs, "axes")
    calls = parse_axes(state, votes, slots)
    table = kept_axes(calls, votes, slots)
    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(OUT_CSV, index=False)
    invalid = (
        calls.groupby("model")["error"].apply(lambda e: int(e.notna().sum())).to_dict()
    )
    state["axes"] = {
        "at": rt.now(),
        "run": run,
        "slots": slots,
        "answered": calls.groupby("model").size().to_dict(),
        "invalid": invalid,
        "errors": {
            f"{r.model}/{r.vote_id}": r.error
            for r in calls.itertuples()
            if isinstance(r.error, str)
        },
        "status_counts": {
            a: table[f"{a}_status"].value_counts().to_dict() for a in vs.AXES
        },
    }
    state["axes"]["votes_table"] = write_votes(state, table, slots)
    print(
        json.dumps(
            {
                k: state["axes"][k]
                for k in ("answered", "invalid", "status_counts", "votes_table")
            }
        ),
        flush=True,
    )
    print(table[["vote_id", "title_en", *vs.AXES]].to_string(index=False), flush=True)


AXIS_CALL_COLS = [
    "key",
    "vote_id",
    "model",
    "served_model",
    "replicate",
    "codebook_sha",
    "prompt_sha",
    *vs.AXES,
    "reasons",
    "error",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "latency_s",
]


def phase_store(state: dict) -> None:
    from mediapos.remote_inputs import client

    _, votes, _ = rt.load_inputs()
    sb = client()
    models_back = rt.upsert_models(sb, state)
    calls = parse_axes(state, votes, rt.all_slots(state))
    payload = []
    for row in calls[AXIS_CALL_COLS].to_dict("records"):
        p = {c: rt.clean(row[c]) for c in AXIS_CALL_COLS if c != "reasons"}
        p["reasons"] = row["reasons"] if isinstance(row["reasons"], dict) else None
        for c in ("replicate", "input_tokens", "output_tokens", "reasoning_tokens"):
            if p[c] is not None:
                p[c] = int(p[c])
        payload.append(p)
    sb.table("vote_axis_calls").upsert(payload).execute()
    back = sb.table("vote_axis_calls").select(",".join(AXIS_CALL_COLS)).execute().data

    def canon(rows):
        return {
            r["key"]: json.dumps(
                {
                    c: (round(r[c], 6) if isinstance(r[c], float) else r[c])
                    for c in AXIS_CALL_COLS
                },
                sort_keys=True,
                ensure_ascii=False,
            )
            for r in rows
        }

    lc, rc = canon(payload), canon(back)
    table = kept_axes(
        parse_axes(state, votes, rt.active_slots(state)), votes, rt.active_slots(state)
    )
    disk = pd.read_csv(OUT_CSV, dtype=str, keep_default_na=False)
    same_csv = disk.equals(
        table.astype(str).replace({"None": ""}).fillna("").reindex(columns=disk.columns)
    )
    state["store_axes"] = {
        "at": rt.now(),
        "models": models_back,
        "calls": {"local": len(lc), "remote": len(rc), "identical": lc == rc},
        "votes": write_votes(state, table, rt.active_slots(state)),
        "vote_axes_csv_matches_calls": bool(same_csv),
    }
    print(json.dumps(state["store_axes"], indent=1, default=str), flush=True)
    if not (lc == rc and state["store_axes"]["votes"]["identical"]):
        rt.save_state(state)
        raise SystemExit("Supabase rows differ from the local tables")


PHASES = {"probe": phase_probe, "run": phase_run, "store": phase_store}


def main() -> int:
    args = sys.argv[1:]
    if len(args) != 1 or args[0] not in PHASES:
        print(f"usage: 28_vote_axes.py {{{'|'.join(PHASES)}}}")
        return 2
    return rt.run_phase(PHASES, args[0], "28")


if __name__ == "__main__":
    raise SystemExit(main())
