"""Build the tone page's data and serve it on localhost (spec § 6.2).

    .venv/bin/python scripts/11_serve_tone_viz.py [--port 8000] [--build-only]

1. builds data/interim/tone_viz/data.json from the local parquet files
   (09_fetch_tone_results.py), the diagnostics JSON (10_tone_diagnostics.py),
   the inputs and data/review/a631_camps.csv;
2. serves viz/tone/ at http://127.0.0.1:PORT/, with /data.json mapped to that
   file; binds to 127.0.0.1 only.

data.json holds model quotes, i.e. article excerpts: it stays under
data/interim/ (gitignored) and is never committed or published.
"""

from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pandas as pd

from mediapos.config import DATA_INTERIM, DATA_REVIEW, REPO_ROOT
from mediapos.tone_llm import PROMPT_SHA, codebook_text, sha256
from mediapos.tone_viz import (
    CAMPS,
    PUBLISHER,
    PUBLISHER_ORDER,
    colour_limit,
    outlet_entities,
    v1_cells,
    v2_points,
)

VIZ_DIR = REPO_ROOT / "viz" / "tone"
OUT_DIR = DATA_INTERIM / "tone_viz"
DATA_FILE = OUT_DIR / "data.json"
INPUTS = DATA_INTERIM / "remote_inputs"


def clean(obj):
    """JSON without NaN: NaN and pandas NA become null."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, float) and math.isnan(obj):
        return None
    if obj is pd.NA or obj is None:
        return None
    if hasattr(obj, "item"):
        return clean(obj.item())
    return obj


def build() -> dict:
    codebook_sha = sha256(codebook_text())
    calls = pd.read_parquet(DATA_INTERIM / "a631_tone_llm_calls.parquet")
    keep = (calls["codebook_sha"] == codebook_sha) & (calls["prompt_sha"] == PROMPT_SHA)
    calls = calls[keep & (calls["replicate"] == 0)]
    diag = json.loads((DATA_INTERIM / "a631_tone_llm_diagnostics.json").read_text())
    slots = diag["models_used"]
    pairs = pd.read_parquet(DATA_INTERIM / "a631_tone_llm_pairs.parquet")
    pairs = pairs[(pairs["codebook_sha"] == codebook_sha) & (pairs["replicate"] == 0)]
    camps = pd.read_csv(DATA_REVIEW / "a631_camps.csv").set_index("entity")["camp"]
    pairs = pairs.assign(camp=pairs["entity"].map(camps).fillna("none"))
    articles = pd.read_parquet(INPUTS / "articles.parquet").set_index("id")
    mentions = pd.read_parquet(INPUTS / "mentions.parquet")
    entities = pd.read_parquet(INPUTS / "entities.parquet").set_index("entity")

    scores = ["median", "mean", *slots]
    v1 = {}
    for prefix, cond in (("u", "unmasked"), ("m", "masked")):
        for s in scores:
            cells = v1_cells(pairs, f"{prefix}_{s}")
            v1[f"{cond}/{s}"] = cells.to_dict("records")
    limit = colour_limit(pd.DataFrame(v1["unmasked/median"]))
    ents = entities.reset_index()
    per_outlet = {
        cond: outlet_entities(pairs, ents, f"{p}_median").to_dict("records")
        for p, cond in (("u", "unmasked"), ("m", "masked"))
    }
    v2 = {
        cond: v2_points(pairs, mentions, camps, f"{p}_median").to_dict("records")
        for p, cond in (("u", "unmasked"), ("m", "masked"))
    }

    # Pair explorer: every call of the pair, with its quotes and cues.
    by_pair: dict = {}
    for r in calls.itertuples():
        lab = None if isinstance(r.error, str) else ("n/a" if r.is_na is True else
                                                      int(r.label))  # fmt: skip
        by_pair.setdefault((r.article_id, r.entity), {}).setdefault(r.condition, {})[
            r.model
        ] = {
            "label": lab,
            "error": r.error,
            "cues": json.loads(r.cues) if r.cues else [],
            "quotes": json.loads(r.quotes) if r.quotes else [],
        }
    explorer = []
    for p in pairs.itertuples():
        calls_p = by_pair.get((p.article_id, p.entity), {})
        labs = [c["label"] for c in calls_p.get("unmasked", {}).values()
                if isinstance(c["label"], int)]  # fmt: skip
        explorer.append({
            "article_id": p.article_id,
            "outlet": p.medium_code,
            "head": articles.at[p.article_id, "head"],
            "entity": p.entity,
            "label": entities["label"].get(p.entity, p.entity),
            "kind": entities["kind"].get(p.entity),
            "camp": p.camp,
            "u_median": p.u_median, "u_mean": p.u_mean, "u_is_na": p.u_is_na,
            "m_median": p.m_median, "m_mean": p.m_mean, "m_is_na": p.m_is_na,
            "delta_median": p.delta_median, "m_leak_count": p.m_leak_count,
            "spread": (max(labs) - min(labs)) if len(labs) >= 2 else 0,
            "calls": calls_p,
        })  # fmt: skip
    explorer.sort(key=lambda e: (-e["spread"], e["outlet"], e["label"] or ""))

    counts = articles.groupby("medium_code").agg(
        name=("medium_name", "first"), n_articles=("head", "size")
    )
    outlets = [
        {"code": c, "name": r.name, "publisher": PUBLISHER.get(c, "other"),
         "n_articles": int(r.n_articles)}
        for c, r in counts.iterrows()
    ]  # fmt: skip
    return clean({
        "meta": {
            "generated": datetime.now(UTC).isoformat(timespec="seconds"),
            "codebook_sha": codebook_sha, "prompt_sha": PROMPT_SHA,
            "models": slots, "scores": scores, "camps": list(CAMPS),
            "publishers": PUBLISHER_ORDER, "colour_limit": limit,
            "exploratory": not diag["go"]["tone_may_weight_graph"],
        },
        "diagnostics": diag,
        "outlets": outlets,
        "v1": v1,
        "v2": v2,
        "per_outlet": per_outlet,
        "scatter": pairs[["u_median", "m_median", "camp"]].dropna(
            subset=["u_median", "m_median"]).to_dict("records"),
        "pairs": explorer,
    })  # fmt: skip


class Handler(SimpleHTTPRequestHandler):
    def translate_path(self, path: str) -> str:
        if path.split("?", 1)[0] == "/data.json":
            return str(DATA_FILE)
        return super().translate_path(path)

    def end_headers(self) -> None:
        # Local exploration page: always serve the current file, never a cache.
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:
        pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--build-only", action="store_true")
    args = ap.parse_args()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    data = build()
    DATA_FILE.write_text(json.dumps(data, ensure_ascii=False))
    size = DATA_FILE.stat().st_size / 1e6
    print(f"{DATA_FILE.relative_to(REPO_ROOT)}: {size:.1f} MB, "
          f"{len(data['pairs']):,} pairs, keys {sorted(data)}")  # fmt: skip
    if args.build_only:
        return
    server = ThreadingHTTPServer(
        ("127.0.0.1", args.port), partial(Handler, directory=str(VIZ_DIR))
    )
    print(f"serving http://127.0.0.1:{args.port}/  (Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
