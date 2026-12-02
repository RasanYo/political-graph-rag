"""Supabase persistence of the LLM tone run: run rows, call rows, existing keys.

Goes through the `supabase` client with the secret key only (see
`mediapos.remote_inputs.client`). The v2 columns of `tone_calls`
(`supabase/migrations/*_tone_calls_v2.sql`) may not exist yet, so every v2
field is also written into `raw["_v2"]`; `scripts/13_backfill_v2_columns.py`
copies them into the columns once the migration is applied.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime

import httpx
from postgrest.exceptions import APIError
from supabase import Client

from .remote_inputs import client

V1_COLUMNS = (
    "key", "run_id", "article_id", "entity", "model", "served_model", "provider",
    "condition", "codebook_sha", "label", "is_na", "quotes", "quotes_valid",
    "raw", "tokens_in", "tokens_out", "error",
)  # fmt: skip
V2_FIELDS = (
    "cues",
    "n_quotes",
    "n_quotes_valid",
    "leak_count",
    "replicate",
    "prompt_sha",
)
PAGE = 1000


def _retry(fn, attempts: int = 5):
    """Run a Supabase request, retrying transient network and 5xx errors."""
    for i in range(attempts):
        try:
            return fn()
        except (httpx.HTTPError, APIError) as e:
            code = getattr(e, "code", None)
            transient = not isinstance(e, APIError) or str(code).startswith(
                ("5", "PGRST0")
            )
            if i == attempts - 1 or not transient:
                raise
            time.sleep(2**i)
    raise AssertionError("unreachable")


class ToneStore:
    def __init__(self, sb: Client | None = None):
        self.sb = sb or client()

    # ------------------------------------------------------------ runs ----

    def start_run(
        self, run_id: str, git_commit: str, codebook_sha: str, models: dict
    ) -> None:
        row = {
            "run_id": run_id,
            "git_commit": git_commit,
            "codebook_sha": codebook_sha,
            "models": models,
            "status": "running",
        }
        _retry(lambda: self.sb.table("tone_runs").insert(row).execute())

    def finish_run(self, run_id: str, status: str, counts: dict) -> None:
        runs = self.sb.table("tone_runs")
        current = _retry(
            lambda: runs.select("models").eq("run_id", run_id).execute()
        ).data
        models = dict(current[0]["models"] or {}) if current else {}
        models["_counts"] = counts  # no counts column in v1: kept beside the models
        _retry(
            lambda: (
                runs.update(
                    {
                        "status": status,
                        "finished_at": datetime.now(UTC).isoformat(),
                        "models": models,
                    }
                )
                .eq("run_id", run_id)
                .execute()
            )
        )

    # ----------------------------------------------------------- calls ----

    def existing_keys(self, codebook_sha: str, with_errors: bool = True) -> set[str]:
        """Every key already stored for this codebook (the key holds prompt_sha)."""
        return {r["key"] for r in self.rows("key, error", codebook_sha)
                if with_errors or r["error"] is None}  # fmt: skip

    def errored_keys(self, codebook_sha: str) -> set[str]:
        return {r["key"] for r in self.rows("key, error", codebook_sha) if r["error"]}

    def rows(self, columns: str, codebook_sha: str | None = None) -> Iterator[dict]:
        """Every row of tone_calls, paged by key so the pages are stable."""
        last = ""
        while True:

            def page(last=last):
                q = self.sb.table("tone_calls").select(columns)
                if codebook_sha:
                    q = q.eq("codebook_sha", codebook_sha)
                return q.gt("key", last).order("key").limit(PAGE).execute()

            data = _retry(page).data
            yield from data
            if len(data) < PAGE:
                return
            last = data[-1]["key"]

    def upsert_calls(self, rows: list[dict]) -> None:
        if rows:
            _retry(
                lambda: (
                    self.sb.table("tone_calls")
                    .upsert(rows, on_conflict="key")
                    .execute()
                )
            )
