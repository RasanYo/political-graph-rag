"""Store the articles kept by the vote filter in Supabase (`articles`, `article_votes`).

    .venv/bin/python -u scripts/21_store_vote_filter.py

Reads data/out/vote_filter_labels_exploratory.parquet (the labels the user
accepted, see `user_decision` in data/out/vote_filter.json), keeps the rows
whose `main` is a proposal id, and upserts:

- `articles`: one row per kept article (id, outlet, time, language, quarter
  file holding its text);
- `article_votes`: article x proposal, with the voting day, the lag in days and
  the provenance of the label (model, cut, prompt hash, labels file sha256).

Then reads both tables back and checks they hold exactly the local rows.
Writes the outcome to data/out/vote_filter.json under `supabase`.
No article text is read or sent: ids, codes, dates and labels only.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd

from mediapos.config import DATA_OUT
from mediapos.manifest import sha256_file
from mediapos.remote_inputs import client

LABELS = DATA_OUT / "vote_filter_labels_exploratory.parquet"
STATE = DATA_OUT / "vote_filter.json"
BATCH = 1_000
NOT_KEPT = ("none", "roundup", "invalid")


def read_all(sb, table: str, columns: str) -> list[dict]:
    rows, start = [], 0
    while True:
        page = (
            sb.table(table)
            .select(columns)
            .range(start, start + BATCH - 1)
            .execute()
            .data
        )
        rows += page
        if len(page) < BATCH:
            return rows
        start += BATCH


def main() -> int:
    labels_sha = sha256_file(LABELS)
    lab = pd.read_parquet(LABELS)
    kept = lab[lab["main"].notna() & ~lab["main"].isin(NOT_KEPT)].copy()
    if kept.duplicated(["id", "main"]).any():
        raise SystemExit("duplicate (article, vote) rows in the labels")
    local = pd.to_datetime(kept["pubtime"], utc=True).dt.tz_convert("Europe/Zurich")
    kept["local_date"] = local.dt.date
    kept["quarter"] = local.dt.year.astype(str) + "Q" + local.dt.quarter.astype(str)
    kept["lag_days"] = (
        pd.to_datetime(kept["local_date"]) - pd.to_datetime(kept["voting_day"])
    ).dt.days

    sb = client()
    known = {r["vote_id"] for r in read_all(sb, "votes", "vote_id")}
    unknown = sorted(set(kept["main"]) - known)
    if unknown:
        raise SystemExit(f"vote ids absent from public.votes: {unknown}")

    articles = (
        kept.drop_duplicates("id")
        .assign(
            article_id=lambda d: d["id"],
            pubtime=lambda d: pd.to_datetime(d["pubtime"], utc=True).map(
                lambda t: t.isoformat()
            ),
            local_date=lambda d: d["local_date"].map(lambda x: x.isoformat()),
        )[["article_id", "medium_code", "pubtime", "local_date", "language", "quarter"]]
        .to_dict(orient="records")
    )
    links = kept.assign(
        article_id=kept["id"],
        vote_id=kept["main"],
        labels_sha256=labels_sha,
        cut=kept["cut"].astype(int),
        lag_days=kept["lag_days"].astype(int),
    )[
        [
            "article_id",
            "vote_id",
            "voting_day",
            "lag_days",
            "model",
            "cut",
            "prompt_hash",
            "labels_sha256",
        ]
    ].to_dict(orient="records")  # fmt: skip
    for i in range(0, len(articles), BATCH):
        sb.table("articles").upsert(articles[i : i + BATCH]).execute()
    for i in range(0, len(links), BATCH):
        sb.table("article_votes").upsert(links[i : i + BATCH]).execute()
    print(
        f"upserted {len(articles):,} articles, {len(links):,} article_votes", flush=True
    )

    back_a = {r["article_id"] for r in read_all(sb, "articles", "article_id")}
    back_l = {
        (r["article_id"], r["vote_id"])
        for r in read_all(sb, "article_votes", "article_id,vote_id")
    }
    want_a = {a["article_id"] for a in articles}
    want_l = {(x["article_id"], x["vote_id"]) for x in links}
    check = {
        "articles_match": back_a == want_a,
        "article_votes_match": back_l == want_l,
        "articles_remote": len(back_a),
        "article_votes_remote": len(back_l),
        "missing_remote": len(want_l - back_l),
        "extra_remote": len(back_l - want_l),
    }
    print(json.dumps(check))

    state = json.loads(STATE.read_text())
    state["supabase"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tables": ["articles", "article_votes"],
        "migration": "supabase/migrations/20261204180000_vote_filter.sql",
        "labels_file": str(LABELS.relative_to(DATA_OUT.parent.parent)),
        "labels_sha256": labels_sha,
        "rows": {"articles": len(articles), "article_votes": len(links)},
        "read_back": check,
    }
    STATE.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    return 0 if check["articles_match"] and check["article_votes_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
