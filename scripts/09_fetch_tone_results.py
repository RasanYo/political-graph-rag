"""Supabase -> local parquet: every tone call, and the per-pair table.

    .venv/bin/python scripts/09_fetch_tone_results.py
    .venv/bin/python scripts/09_fetch_tone_results.py --pilot-review

Writes (gitignored, they hold model quotes, i.e. article excerpts):
- data/interim/a631_tone_llm_calls.parquet: one row per call, with the v2
  fields taken from the columns when the v2 migration is applied, else from
  raw->'_v2';
- data/interim/a631_tone_llm_pairs.parquet: one row per (article, entity,
  replicate, codebook, prompt), computed by `mediapos.tone_llm.pair_table`
  with the rules of the `tone_pairs` view, so it does not depend on the view.

`--pilot-review` also exports the pilot rows (runs whose id holds `-pilot`)
to data/interim/pilot_review.parquet and pilot_review.md, and prints the
automatic pilot gate per model.
"""

from __future__ import annotations

import argparse
import json

import pandas as pd

from mediapos.config import DATA_INTERIM
from mediapos.tone_llm import pair_table
from mediapos.tone_store import ToneStore

CALLS_FILE = DATA_INTERIM / "a631_tone_llm_calls.parquet"
PAIRS_FILE = DATA_INTERIM / "a631_tone_llm_pairs.parquet"
REVIEW_PARQUET = DATA_INTERIM / "pilot_review.parquet"
REVIEW_MD = DATA_INTERIM / "pilot_review.md"
GATE_FILE = DATA_INTERIM / "pilot_gate.json"
INPUTS = DATA_INTERIM / "remote_inputs"

V1 = (
    "key, run_id, article_id, entity, model, served_model, provider, condition, "
    "codebook_sha, label, is_na, quotes, raw, tokens_in, tokens_out, error, created_at"
)
V2 = ("cues", "n_quotes", "n_quotes_valid", "leak_count", "replicate", "prompt_sha")
EXTRA = ("model_id", "medium_code", "pubtime", "kind", "attempts", "cost",
         "reasoning_tokens")  # fmt: skip

# Pilot gate (task brief, fixed before the pilot): per model.
GATE = {"invalid_max": 0.10, "quoted_min": 0.90, "na_max": 0.60}


def fetch() -> pd.DataFrame:
    rows = []
    for r in ToneStore().rows(V1):
        raw = r.pop("raw") or {}
        v2 = raw.get("_v2") or {}
        resp = raw.get("response") or {}
        choices = resp.get("choices") or [{}]
        r["content"] = (choices[0].get("message") or {}).get("content")
        for f in (*V2, *EXTRA):
            r[f] = v2.get(f)
        rows.append(r)
    calls = pd.DataFrame(rows)
    calls["pubtime"] = pd.to_datetime(calls["pubtime"], utc=True)
    for col in ("label", "n_quotes", "n_quotes_valid", "leak_count", "replicate"):
        calls[col] = calls[col].astype("Int64")
    for col in ("quotes", "cues"):
        calls[col] = calls[col].map(lambda v: json.dumps(v, ensure_ascii=False))
    return calls


def pairs_from(calls: pd.DataFrame) -> pd.DataFrame:
    slots = [
        s for s in ("haiku", "mistral", "qwen", "luna") if s in set(calls["model"])
    ]
    frame = calls.astype({"label": object, "leak_count": object})
    frame["label"] = frame["label"].map(lambda v: None if pd.isna(v) else int(v))
    pairs = pair_table(frame, slots)
    meta = calls.groupby(["article_id"]).agg(
        medium_code=("medium_code", "first"), pubtime=("pubtime", "min")
    )
    return pairs.merge(meta, left_on="article_id", right_index=True, how="left")


def gate(calls: pd.DataFrame) -> dict:
    """Per model: invalid rate, quoted share among labels, n/a rate."""
    out = {}
    for model, g in calls.groupby("model"):
        n = len(g)
        invalid = g["error"].notna()
        valid = g[~invalid]
        na = valid["is_na"].eq(True)
        # A label was answered (not n/a) and parsed: valid labels plus the ones
        # rejected only for lack of a valid quote.
        labelled = g[(g["error"].isna() & ~g["is_na"].eq(True))
                     | g["error"].eq("no valid quote")]  # fmt: skip
        quoted = (labelled["n_quotes_valid"].fillna(0) > 0).mean()
        m = {
            "calls": n,
            "invalid_rate": invalid.mean(),
            "invalid_reasons": g.loc[invalid, "error"]
            .str[:40]
            .value_counts()
            .to_dict(),
            "quoted_share_among_labels": quoted,
            "na_rate_of_valid": na.mean() if len(valid) else None,
            "na_rate_of_all": g["is_na"].eq(True).mean(),
        }
        m["pass"] = bool(
            m["invalid_rate"] <= GATE["invalid_max"]
            and quoted >= GATE["quoted_min"]
            and m["na_rate_of_valid"] is not None
            and m["na_rate_of_valid"] <= GATE["na_max"]
        )
        out[model] = m
    return out


def review(calls: pd.DataFrame) -> None:
    pilot = calls[calls["run_id"].str.contains("-pilot", na=False)].copy()
    if pilot.empty:
        print("No pilot rows.")
        return
    cols = ["article_id", "entity", "medium_code", "kind", "condition", "model",
            "label", "is_na", "error", "cues", "quotes", "n_quotes",
            "n_quotes_valid", "leak_count", "codebook_sha", "run_id"]  # fmt: skip
    pilot = pilot[cols].sort_values(["article_id", "entity", "condition", "model"])
    pilot["masked"] = pilot["condition"].eq("masked")
    pilot.to_parquet(REVIEW_PARQUET, index=False)

    ents = pd.read_parquet(INPUTS / "entities.parquet").set_index("entity")["label"]
    heads = pd.read_parquet(INPUTS / "articles.parquet").set_index("id")["head"]
    lines = ["# Pilot review (local only: holds article excerpts)\n"]
    for (aid, ent), g in pilot.groupby(["article_id", "entity"], sort=False):
        lines.append(f"## {ents.get(ent, ent)} — {heads.get(aid, '')} "
                     f"({g['medium_code'].iloc[0]}, article {aid})\n")  # fmt: skip
        for r in g.itertuples():
            lab = "n/a" if r.is_na is True else r.label
            lines.append(f"- **{r.condition} / {r.model}**: label `{lab}`, "
                         f"cues {r.cues}, quotes {r.n_quotes_valid}/{r.n_quotes} valid"
                         + (f", leak {r.leak_count}" if r.masked else "")
                         + (f", **error: {r.error}**" if r.error else ""))  # fmt: skip
            for q in json.loads(r.quotes) or []:
                lines.append(f"    > {q}")
        lines.append("")
    REVIEW_MD.write_text("\n".join(lines), encoding="utf-8")
    n_pairs = pilot.groupby(["article_id", "entity"]).ngroups
    print(f"Pilot review: {len(pilot)} rows, {n_pairs} pairs -> "
          f"{REVIEW_PARQUET.name}, {REVIEW_MD.name}")  # fmt: skip

    for sha, g in pilot.groupby("codebook_sha"):
        res = gate(calls.loc[g.index])
        print(f"Pilot gate, codebook {sha[:12]} (invalid <= 10 %, quoted >= 90 %, "
              f"n/a <= 60 %):")  # fmt: skip
        for model, m in res.items():
            print(f"  {model:8} {'PASS' if m['pass'] else 'FAIL'}  "
                  f"invalid {m['invalid_rate']:.1%} {m['invalid_reasons']}  "
                  f"quoted {m['quoted_share_among_labels']:.1%}  "
                  f"n/a {m['na_rate_of_valid']:.1%} of valid "
                  f"({m['na_rate_of_all']:.1%} of all)")  # fmt: skip
        GATE_FILE.write_text(json.dumps({sha: res}, indent=2, default=float))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pilot-review", action="store_true")
    args = ap.parse_args()
    calls = fetch()
    DATA_INTERIM.mkdir(parents=True, exist_ok=True)
    calls.to_parquet(CALLS_FILE, index=False)
    pairs = pairs_from(calls)
    pairs.to_parquet(PAIRS_FILE, index=False)
    print(f"{len(calls):,} calls -> {CALLS_FILE.name}; {len(pairs):,} pair rows "
          f"-> {PAIRS_FILE.name}")  # fmt: skip
    counts = calls.groupby(["codebook_sha", "replicate", "model", "condition"]).size()
    counts.index = counts.index.set_levels(
        [s[:12] for s in counts.index.levels[0]], level=0
    )
    print(counts.to_string())
    if args.pilot_review:
        review(calls)


if __name__ == "__main__":
    main()
