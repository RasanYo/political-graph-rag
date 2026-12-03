"""Copy the v2 fields of tone_calls from raw->'_v2' into their columns.

    .venv/bin/python scripts/07_apply_migrations.py      # adds the columns
    .venv/bin/python scripts/13_backfill_v2_columns.py   # fills them
    .venv/bin/python scripts/07_apply_migrations.py      # NOT NULL, drop quotes_valid

The scoring run happened before the v2 migration could be applied (the remote
session had no Postgres connection), so every v2 field was written into
`raw["_v2"]`. This script reads each row, takes those fields, and writes them
back with an upsert on `key`. It only fills a column that is still null, so it
can be rerun safely. At the end it checks that no row is left with a null
`prompt_sha` or `replicate` and prints the counts.
"""

from __future__ import annotations

import sys

from postgrest.exceptions import APIError

from mediapos.tone_store import ToneStore, _retry

FIELDS = (
    "cues",
    "n_quotes",
    "n_quotes_valid",
    "leak_count",
    "replicate",
    "prompt_sha",
    "medium_code",
    "pubtime",
)
BATCH = 200


def main() -> None:
    store = ToneStore()
    try:
        store.sb.table("tone_calls").select("prompt_sha").limit(0).execute()
    except APIError as e:
        sys.exit(f"v2 columns missing ({e.message}): apply the migration first.")

    columns = "key, raw, " + ", ".join(FIELDS)
    pending, seen, filled = [], 0, 0
    for row in store.rows(columns):
        seen += 1
        v2 = (row["raw"] or {}).get("_v2")
        if v2 is None:
            continue
        update = {
            f: v2.get(f) for f in FIELDS if row[f] is None and v2.get(f) is not None
        }
        if update:
            pending.append({"key": row["key"], **update})
        if len(pending) >= BATCH:
            filled += flush(store, pending)
    filled += flush(store, pending)

    missing = [r["key"] for r in store.rows("key, prompt_sha, replicate")
               if r["prompt_sha"] is None or r["replicate"] is None]  # fmt: skip
    print(f"{seen:,} rows read, {filled:,} updated, {len(missing):,} still missing v2")
    if missing:
        sys.exit("some rows have no raw._v2: inspect them before setting NOT NULL")
    print("Now rerun scripts/07_apply_migrations.py to set the NOT NULL constraints.")


def flush(store: ToneStore, pending: list[dict]) -> int:
    """Update rows one by one: a partial upsert would null the other columns."""
    n = 0
    for row in pending:
        key = row.pop("key")
        # Retried: Supabase closes an HTTP/2 connection after ~10,000 requests,
        # and the next call has to reconnect.
        _retry(
            lambda row=row, key=key: (
                store.sb.table("tone_calls").update(row).eq("key", key).execute()
            )
        )
        n += 1
    pending.clear()
    return n


if __name__ == "__main__":
    main()
