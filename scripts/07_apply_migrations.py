"""Apply supabase/migrations/*.sql in order, then smoke-test the tables.

    .venv/bin/python scripts/07_apply_migrations.py [--print-sql] [--pooler HOST]

The migrations go over SUPABASE_CONNECTION_STRING (direct Postgres), from
any machine that has it. The smoke test then goes through the `supabase` client with the
secret key alone -- the path the remote tone run uses: insert a `_smoke` row
into tone_runs, read it back, delete it. It also checks that the four vote
inventory tables and the two continuous-pull tables exist and answer
through the secret key.

Every migration is idempotent, so the script reapplies all of them.
`--pooler aws-1-eu-west-1.pooler.supabase.com` goes through the IPv4 session
pooler, for machines without IPv6 (WSL). If the connection fails, it stops
with the error; `--print-sql` prints the SQL to paste into the Supabase SQL
editor instead.
"""

from __future__ import annotations

import os
import sys
from urllib.parse import unquote, urlsplit

import psycopg
from dotenv import load_dotenv
from postgrest.exceptions import APIError

from mediapos.config import REPO_ROOT
from mediapos.remote_inputs import client

MIGRATIONS = sorted((REPO_ROOT / "supabase" / "migrations").glob("*.sql"))
SMOKE_ID = "_smoke"
VOTE_TABLES = ("votes", "actors", "vote_results", "party_recommendations")
CORPUS_TABLES = ("corpus_pulls", "outlet_month_counts")


def conninfo() -> dict[str, str]:
    """The connection URL as keyword arguments.

    Split on the last `@` by hand: a password holding an unescaped `@` or `:`
    would otherwise be read as part of the host by libpq's URL parser.
    """
    load_dotenv()
    value = os.environ.get("SUPABASE_CONNECTION_STRING")
    if not value:
        raise RuntimeError("SUPABASE_CONNECTION_STRING must be set")
    scheme, sep, rest = value.partition("://")
    if not sep or scheme not in ("postgres", "postgresql"):
        raise ValueError("SUPABASE_CONNECTION_STRING is not a postgresql:// URL")
    credentials, _, location = rest.rpartition("@")
    user, _, password = credentials.partition(":")
    address = urlsplit(f"//{location}")
    return {
        "user": unquote(user),
        "password": unquote(password),
        "host": address.hostname or "",
        "port": str(address.port or 5432),
        "dbname": address.path.lstrip("/") or "postgres",
    }


def pooled(info: dict[str, str]) -> dict[str, str]:
    """Route through the Supabase session pooler when `--pooler HOST` is given.

    The direct host (db.<ref>.supabase.co) is IPv6-only, and WSL has no IPv6.
    The session pooler speaks IPv4 on the same port and wants the user as
    `postgres.<ref>`; the password is unchanged.
    """
    args = sys.argv[1:]
    if "--pooler" not in args:
        return info
    host = args[args.index("--pooler") + 1]
    ref = info["host"].split(".")[1]
    return info | {"host": host, "user": f"{info['user']}.{ref}", "port": "5432"}


def apply() -> None:
    with psycopg.connect(**pooled(conninfo()), connect_timeout=15) as conn:
        for path in MIGRATIONS:
            with conn.transaction():
                conn.execute(path.read_text())
            print(f"  applied {path.name}")


def reload_schema() -> None:
    with psycopg.connect(
        **pooled(conninfo()), connect_timeout=15, autocommit=True
    ) as conn:
        conn.execute("notify pgrst, 'reload schema'")


def smoke() -> None:
    sb = client()
    runs, calls = sb.table("tone_runs"), sb.table("tone_calls")
    runs.insert({"run_id": SMOKE_ID, "status": "smoke"}).execute()
    calls.insert(
        {
            "key": SMOKE_ID,
            "run_id": SMOKE_ID,
            "article_id": SMOKE_ID,
            "entity": SMOKE_ID,
            "model": SMOKE_ID,
            "condition": "masked",
            "codebook_sha": SMOKE_ID,
            "prompt_sha": SMOKE_ID,  # NOT NULL once tone_calls_v2 is backfilled
            "replicate": 0,
            "label": 0,
            "raw": {"smoke": True},
        }
    ).execute()
    run = runs.select("*").eq("run_id", SMOKE_ID).execute().data
    call = calls.select("key, run_id, label, raw").eq("key", SMOKE_ID).execute().data
    assert len(run) == 1 and run[0]["status"] == "smoke", run
    assert len(call) == 1 and call[0]["raw"] == {"smoke": True}, call
    print(f"  tone_runs read back:  {run[0]}")
    print(f"  tone_calls read back: {call[0]}")

    calls.delete().eq("key", SMOKE_ID).execute()
    runs.delete().eq("run_id", SMOKE_ID).execute()
    left_calls = calls.select("key").eq("key", SMOKE_ID).execute().data
    left_runs = runs.select("run_id").eq("run_id", SMOKE_ID).execute().data
    assert left_calls == [] and left_runs == [], (left_calls, left_runs)
    print("  deleted; no _smoke row left in either table")

    for name in (*VOTE_TABLES, *CORPUS_TABLES):
        count = sb.table(name).select("*", count="exact", head=True).execute().count
        assert count is not None, f"{name}: no count returned"
        print(f"  {name} exists: {count:,} rows")


def main() -> None:
    if "--print-sql" in sys.argv[1:]:
        for path in MIGRATIONS:
            print(f"-- {path.name}\n{path.read_text()}")
        return

    print("Migrations:")
    try:
        apply()
    except psycopg.OperationalError as e:
        sys.exit(f"Connection failed: {e}\nRerun with --print-sql and paste it.")

    print("Smoke test through the secret key:")
    try:
        smoke()
    except APIError as e:
        print(f"  PostgREST error ({e.code}: {e.message}); reloading schema, one retry")
        reload_schema()
        smoke()


if __name__ == "__main__":
    main()
