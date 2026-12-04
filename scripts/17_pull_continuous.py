"""Pull every article of the outlet set, one query per quarter, 2017Q1 -> 2026Q4.

    .venv/bin/python -u scripts/17_pull_continuous.py --validate
    .venv/bin/python -u scripts/17_pull_continuous.py

Reference: docs/continuous_pull_spec.md, sections 3-5.

`--validate` builds the 40 queries, checks them locally (codes against
swissdox_sources.json, quarters contiguous, YAML shape), then submits each with
`test=1`, PACE_SECONDS apart. Nothing is compiled. Always run it first.

The default mode pulls. Up to MAX_IN_FLIGHT quarters compile server-side at
once, submitted SUBMIT_PACE_SECONDS apart; one /status call per cycle polls
them all, and each finished quarter is streamed to
data/corpus/continuous/<YYYY>Q<n>.tsv.xz, measured, and its receipt written to
data/out/continuous_pull_receipts.json, by this one process. Resuming is
implicit:

- a quarter whose archive is on disk with the sha256 of its receipt is skipped;
- a quarter submitted but not downloaded (timeout, crash, failed download) is
  polled again under the SAME query id, never resubmitted;
- a quarter whose receipt is `done` but whose archive is missing or differs
  stops the run: that needs a person, not a second paid compile;
- a quarter the server reported as failed is resubmitted on the next run.

Output carries counts, codes, dates and hashes only, never article text.
"""

from __future__ import annotations

import argparse
import hashlib
import time
from datetime import UTC, date, datetime, timedelta

import requests

from mediapos import pull
from mediapos import queries as q
from mediapos.config import REPO_ROOT
from mediapos.manifest import sha256_file

# Between two real submits. The validation endpoint 500s under bursts; assume
# the compile endpoint does too (same value as 04_pull_all.py).
SUBMIT_PACE_SECONDS = 20
# A compile has waited 50 min in the queue on this account; a full quarter is
# ~94 k articles. Past this the receipt stays `submitted` and a rerun resumes.
WAIT_TIMEOUT_SECONDS = 6 * 3600
# Queries compiling server-side at once. Submits stay SUBMIT_PACE_SECONDS
# apart; a bounded number in flight keeps the shared service from being
# flooded with 40 full-corpus compiles.
MAX_IN_FLIGHT = 4
# One /status call per cycle covers every query in flight.
POLL_SECONDS = 30
# A failed download is retried within the run before the quarter is given up.
DOWNLOAD_ATTEMPTS = 3


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def short(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def local_checks(qs: list[pull.Quarter]) -> dict[str, str]:
    """Codes, contiguity and every YAML, checked before anything is sent."""
    codes = pull.check_codes()
    print(f"codes: {len(codes)} read from outlets.csv, all in swissdox_sources.json")
    print(f"       {' '.join(codes)}")
    pull.check_contiguous(qs)
    if len(qs) != pull.EXPECTED_N_QUARTERS:
        raise ValueError(f"{len(qs)} quarters, expected {pull.EXPECTED_N_QUARTERS}")
    print(
        f"quarters: {len(qs)}, {qs[0].date_from} -> {qs[-1].date_to}, "
        "contiguous, no overlap"
    )
    yamls = {}
    for qr in qs:
        yamls[qr.label] = pull.quarter_query(qr)
        pull.check_query(yamls[qr.label], qr)
    print(
        "queries: all 40 have sources == CODES, one date range, no other filter, "
        f"maxResults {q.MAX_RESULTS:,}, {len(q.COLUMNS)} columns"
    )
    return yamls


def run_validate(qs: list[pull.Quarter]) -> int:
    yamls = local_checks(qs)
    print(
        f"\nserver validation (test=1), {q.PACE_SECONDS} s apart, "
        "3 attempts per query with back-off\n"
    )
    print(f"{'quarter':8} {'from':10} {'to':10} {'yaml':12}  result")
    results: dict[str, tuple[bool, str]] = {}
    for i, qr in enumerate(qs):
        if i:
            time.sleep(q.PACE_SECONDS)
        results[qr.label] = q.validate(yamls[qr.label], name=qr.name)
        ok, msg = results[qr.label]
        print(
            f"{qr.label:8} {qr.date_from} {qr.date_to} {short(yamls[qr.label])}  "
            f"{'OK  ' if ok else 'FAIL'} {msg}",
            flush=True,
        )

    # A non-406 failure is believed only if it survives a second, paced pass
    # with the query sent alone.
    retry = [
        qr
        for qr in qs
        if not results[qr.label][0] and "HTTP 406" not in results[qr.label][1]
    ]
    if retry:
        print(f"\nsecond pass for {len(retry)} non-406 failure(s)")
        for qr in retry:
            time.sleep(q.PACE_SECONDS)
            results[qr.label] = q.validate(yamls[qr.label], name=qr.name)
            ok, msg = results[qr.label]
            print(f"{qr.label:8} {'OK  ' if ok else 'FAIL'} {msg}", flush=True)

    failed = [label for label, (ok, _) in results.items() if not ok]
    print(
        f"\nvalid {len(qs) - len(failed)}/{len(qs)}"
        + (f"; FAILED: {failed}" if failed else "")
    )
    return 1 if failed else 0


def submit_quarter(qr: pull.Quarter, receipts: dict, commit: str) -> str:
    """Submit one quarter and record it as `submitted` before anything else."""
    yaml_text = pull.quarter_query(qr)
    pull.check_query(yaml_text, qr)
    expiration = date.today() + timedelta(days=pull.EXPIRATION_DAYS)
    query_id = q.submit(
        yaml_text,
        name=qr.name,
        comment=f"mediapos continuous pull {qr.label}, git {commit}",
        expiration_date=expiration,
    )
    receipts[qr.label] = {
        "quarter": qr.label,
        "state": "submitted",
        "date_from": qr.date_from.isoformat(),
        "date_to": qr.date_to.isoformat(),
        "query_name": qr.name,
        "query_id": query_id,
        "query_yaml": yaml_text,
        "codes": list(pull.CODES),
        "submitted_at": now(),
        "expiration_date": expiration.isoformat(),
        "git_commit": commit,
    }
    pull.save_receipts(receipts)
    return query_id


def mark_failed(qr: pull.Quarter, receipts: dict, error: str) -> None:
    """The server failed or forgot the query: the next run resubmits it."""
    receipts[qr.label].update(state="failed", error=error[:300], failed_at=now())
    pull.save_receipts(receipts)


def finish_quarter(qr: pull.Quarter, receipts: dict, row: dict) -> None:
    """Download a finished quarter, measure it, and write the receipt."""
    if not row.get("downloadUrl"):
        raise RuntimeError(f"finished with no downloadUrl ({row.get('actualResults')})")
    dest = pull.archive_path(qr)
    part = dest.with_name(dest.name + ".part")
    q.download(row["downloadUrl"], part)
    part.replace(dest)
    measured = pull.measure_archive(dest, qr)
    n = measured["n_articles"]
    receipts[qr.label].update(
        state="done",
        added_on=row.get("addedOn"),
        finished_on=row.get("finishedOn"),
        actual_results=row.get("actualResults"),
        n_articles=n,
        truncated=n >= q.MAX_RESULTS,
        archive_bytes=dest.stat().st_size,
        archive_sha256=sha256_file(dest),
        local_path=str(dest.relative_to(REPO_ROOT)),
        downloaded_at=now(),
        measured=measured,
    )
    receipts[qr.label].pop("error", None)
    pull.save_receipts(receipts)

    lang = measured["by_language"]
    print(
        f"  {qr.label}: {n:,} articles, {dest.stat().st_size / 1e6:,.0f} MB, "
        f"local dates {measured['local_date_min']} -> {measured['local_date_max']}, "
        f"de {lang.get('de', 0):,} fr {lang.get('fr', 0):,} "
        f"other {n - lang.get('de', 0) - lang.get('fr', 0):,}"
    )
    print(
        f"  {qr.label}: codes absent {measured['codes_absent'] or 'none'}, "
        f"unexpected {measured['codes_unexpected'] or 'none'}, "
        f"out of quarter {sum(measured['out_of_bounds_by_code'].values()):,}, "
        f"repeated ids {measured['n_repeated_ids']:,}",
        flush=True,
    )
    if n >= q.MAX_RESULTS:
        print(f"  TRUNCATED: {n:,} == maxResults. Split {qr.label} into months.")


def status_rows(ids: list[str]) -> dict[str, dict]:
    """One /status call for every query in flight; per-id call for any it lacks."""
    rows = {str(r.get("id")): r for r in q.status()}
    for query_id in ids:
        if query_id not in rows:
            single = q.status(query_id)
            if single:
                rows[query_id] = single[0]
    return rows


def elapsed_since(iso: str) -> float:
    return (datetime.now(UTC) - datetime.fromisoformat(iso)).total_seconds()


def run_pull(qs: list[pull.Quarter]) -> int:
    local_checks(qs)
    commit = pull.git_commit()
    receipts = pull.load_receipts()
    failures: list[str] = []
    print(
        f"\npull at git {commit[:12]}, archives in "
        f"{pull.ARCHIVE_DIR.relative_to(REPO_ROOT)}, "
        f"at most {MAX_IN_FLIGHT} queries in flight\n"
    )

    queue: list[pull.Quarter] = []
    in_flight: dict[str, pull.Quarter] = {}
    for qr in qs:
        receipt = receipts.get(qr.label)
        state = receipt.get("state") if receipt else None
        if state == "done":
            if not pull.receipt_valid(receipt, pull.archive_path(qr)):
                raise SystemExit(
                    f"{qr.label}: receipt is done but its archive is missing or "
                    "its sha256 differs. Not resubmitting; investigate by hand."
                )
            print(
                f"[skip] {qr.label}: archive matches receipt "
                f"({receipt['n_articles']:,})"
            )
        elif state == "submitted":
            in_flight[qr.label] = qr
            print(f"[resume] {qr.label}: query {receipt['query_id']}")
        else:
            queue.append(qr)
    total = len(queue) + len(in_flight)
    print(
        f"\n{total} quarters to fetch: {len(in_flight)} resumed, "
        f"{len(queue)} to submit\n",
        flush=True,
    )

    last_submit = 0.0
    attempts: dict[str, int] = {}
    while queue or in_flight:
        # Fill free slots, one submit per SUBMIT_PACE_SECONDS.
        while queue and len(in_flight) < MAX_IN_FLIGHT:
            wait = last_submit + SUBMIT_PACE_SECONDS - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            qr = queue.pop(0)
            try:
                query_id = submit_quarter(qr, receipts, commit)
                in_flight[qr.label] = qr
                print(
                    f"[submit] {qr.label}: {query_id}  {now()}  "
                    f"(in flight: {', '.join(in_flight)})",
                    flush=True,
                )
            except (RuntimeError, requests.RequestException) as exc:
                print(
                    f"[FAILED] {qr.label}: submit: {type(exc).__name__}: "
                    f"{str(exc)[:300]}",
                    flush=True,
                )
                failures.append(qr.label)
            last_submit = time.monotonic()

        try:
            rows = status_rows([receipts[lb]["query_id"] for lb in in_flight])
        except requests.RequestException as exc:
            print(f"[status] error {type(exc).__name__}, retrying", flush=True)
            time.sleep(POLL_SECONDS)
            continue

        progressed = False
        for label, qr in list(in_flight.items()):
            receipt = receipts[label]
            row = rows.get(receipt["query_id"])
            state = row.get("status") if row else None
            if row is None:
                mark_failed(qr, receipts, "query id unknown to /status")
            elif state == "finished":
                print(f"[finished] {label}: compiled, downloading  {now()}", flush=True)
                try:
                    finish_quarter(qr, receipts, row)
                    print(f"[done] {label}  {now()}", flush=True)
                except (RuntimeError, OSError, requests.RequestException) as exc:
                    attempts[label] = attempts.get(label, 0) + 1
                    print(
                        f"[retry] {label}: download attempt {attempts[label]}/"
                        f"{DOWNLOAD_ATTEMPTS}: {type(exc).__name__}: "
                        f"{str(exc)[:300]}",
                        flush=True,
                    )
                    if attempts[label] < DOWNLOAD_ATTEMPTS:
                        continue  # still in flight: next cycle downloads again
                    # Stays `submitted`: a rerun downloads it again, no resubmit.
                    print(f"[FAILED] {label}: download gave up", flush=True)
                    failures.append(label)
            elif state in ("failed", "canceled") or row.get("error"):
                mark_failed(qr, receipts, f"{state}: {row.get('error')}")
            elif elapsed_since(receipt["submitted_at"]) > WAIT_TIMEOUT_SECONDS:
                # Stays `submitted`: a rerun polls the same query id.
                print(
                    f"[FAILED] {label}: still {state!r} after "
                    f"{WAIT_TIMEOUT_SECONDS // 3600} h",
                    flush=True,
                )
                failures.append(label)
            else:
                continue
            if receipts[label].get("state") == "failed":
                print(f"[FAILED] {label}: {receipts[label]['error']}", flush=True)
                failures.append(label)
            del in_flight[label]
            progressed = True
        if in_flight and not progressed:
            time.sleep(POLL_SECONDS)

    receipts = pull.load_receipts()
    done = [r for r in receipts.values() if r.get("state") == "done"]
    print("\n" + "=" * 78)
    print(f"  quarters done   {len(done)}/{len(qs)}")
    print(f"  articles        {sum(r['n_articles'] for r in done):,}")
    print(f"  on disk         {sum(r['archive_bytes'] for r in done) / 1e9:,.2f} GB")
    truncated = [r["quarter"] for r in done if r.get("truncated")]
    if truncated:
        print(f"  TRUNCATED       {truncated}")
    if failures:
        print(f"  FAILED          {failures} -- rerun to resume or retry these")
    print("=" * 78)
    return 1 if failures or truncated or len(done) != len(qs) else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--validate",
        action="store_true",
        help="check locally and submit with test=1 only",
    )
    args = parser.parse_args()
    qs = pull.quarters()
    return run_validate(qs) if args.validate else run_pull(qs)


if __name__ == "__main__":
    raise SystemExit(main())
