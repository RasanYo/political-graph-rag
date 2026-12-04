"""Archives -> Parquet, checks, coverage verdict, then Storage and two tables.

    .venv/bin/python -u scripts/18_corpus_to_parquet.py [--dry-run]

Reference: docs/continuous_pull_spec.md, sections 5-8.

1. Hard checks that need no scan: codes (1), completeness (2), truncation (3),
   archive sha256 against the receipts (4a).
2. One streaming pass per quarter: the archive becomes
   data/corpus/parquet/<YYYY>Q<n>.parquet (skipped when the manifest already
   holds a Parquet built from the same archive with the same parser, and the
   file on disk still has its hash), and every count below is taken in the
   same pass. Parquet rows == archive rows == receipt (4b); every local date
   inside its quarter (5).
3. Reported, not asserted: reproducibility against the 19 calibration windows
   (6), splice overlap, repeated ids, ingestion lag.
4. data/out/continuous_pull_checks.json, outlet_coverage.json and
   continuous_pull_manifest.json are written. A failed hard check stops here.
5. Without --dry-run: upload to the private bucket `corpus`, download every
   object back and compare its sha256 (4c), then fill corpus_pulls and
   outlet_month_counts and read their totals back.

Every number written is recomputed from the archives. No article text leaves
this script: headlines are compared as 8-byte hashes, never stored.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import median
from typing import Any

import pyarrow.parquet as pq
import yaml

from mediapos import corpus, coverage, pull
from mediapos import queries as q
from mediapos.config import DATA_OUT, REPO_ROOT
from mediapos.manifest import sha256_file

BUCKET = "corpus"
MANIFEST_OBJECT = "manifest.json"
CHECKS_PATH = DATA_OUT / "continuous_pull_checks.json"
MANIFEST_PATH = DATA_OUT / "continuous_pull_manifest.json"
COVERAGE_PATH = DATA_OUT / "outlet_coverage.json"
OLD_RECEIPTS = DATA_OUT / "pull_receipts.json"
OLD_QUERIES = DATA_OUT / "queries.csv"

COUNT_MONTHS = pull.months("2017-01", pull.PULL_UNTIL.isoformat()[:7])
LAG_LAST = pull.months("2026-09", "2026-11")
LAG_BEFORE = pull.months("2025-09", "2026-08")
REPRO_FLAG = 0.01  # a per-code difference above 1 % is flagged in the DEVLOG
UPSERT_BATCH = 500


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def outlet_rows() -> list[dict[str, str]]:
    with pull.OUTLETS_CSV.open(newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


SPLICES = [
    tuple(r["codes"].split(">")) for r in outlet_rows() if ">" in r["codes"]
]  # [('TLM', 'NNTLM'), ('ZWA', 'ZWAO'), ('ZWAS', 'ZWSO')]


class Checks:
    def __init__(self) -> None:
        self.results: dict[str, dict[str, Any]] = {}

    def record(self, name: str, passed: bool, detail: Any, hard: bool = True) -> None:
        self.results[name] = {"hard": hard, "passed": bool(passed), "detail": detail}
        tag = ("PASS" if passed else "FAIL") if hard else "INFO"
        shown = detail if isinstance(detail, str) else json.dumps(detail)[:300]
        print(f"  [{tag}] {name}: {shown}", flush=True)

    @property
    def failed(self) -> list[str]:
        return [n for n, r in self.results.items() if r["hard"] and not r["passed"]]


# ------------------------------------------------------------------ tally ----


def head_hash(head: str) -> bytes | None:
    """An 8-byte hash of the normalised headline; None if empty. Never stored."""
    norm = " ".join(head.split()).casefold()
    return hashlib.blake2b(norm.encode(), digest_size=8).digest() if norm else None


def iso_week(day: date) -> str:
    year, week, _ = day.isocalendar()
    return f"{year}-W{week:02d}"


class Tally:
    """Every count the checks and tables need, filled row by row."""

    def __init__(self) -> None:
        self.code_month: Counter[tuple[str, str]] = Counter()
        self.chars: Counter[tuple[str, str]] = Counter()
        self.unique_ids: dict[tuple[str, str], int] = {}
        self.code_day_defr: Counter[tuple[str, str]] = Counter()
        self.splice_codes = {c for pair in SPLICES for c in pair}
        self.heads: dict[str, Counter[tuple[str, bytes]]] = defaultdict(Counter)
        self.empty_heads: Counter[str] = Counter()
        self.per_quarter: dict[str, dict[str, Any]] = {}

    def scan(self, qr: pull.Quarter):
        """A row callback for one quarter, and a function closing the quarter."""
        ids: Counter[str] = Counter()
        ids_by_cell: dict[tuple[str, str], set[str]] = defaultdict(set)
        oob: Counter[str] = Counter()
        n = [0]

        def on_row(row: dict[str, str]) -> None:
            n[0] += 1
            day = pull.local_date(row["pubtime"])
            code, month = row["medium_code"], day.isoformat()[:7]
            cell = (code, month)
            self.code_month[cell] += 1
            self.chars[cell] += int(row["char_count"])
            ids[row["id"]] += 1
            ids_by_cell[cell].add(row["id"])
            if not qr.contains(day):
                oob[code] += 1
            if row["language"] in ("de", "fr"):
                self.code_day_defr[(code, day.isoformat())] += 1
            if code in self.splice_codes:
                h = head_hash(row["head"])
                if h is None:
                    self.empty_heads[code] += 1
                else:
                    self.heads[code][(iso_week(day), h)] += 1

        def close() -> None:
            for cell, members in ids_by_cell.items():
                self.unique_ids[cell] = self.unique_ids.get(cell, 0) + len(members)
            repeated = [c for c in ids.values() if c > 1]
            self.per_quarter[qr.label] = {
                "rows_scanned": n[0],
                "n_repeated_ids": len(repeated),
                "n_rows_of_repeated_ids": sum(repeated),
                "out_of_bounds_by_code": dict(oob.most_common()),
            }

        return on_row, close

    def nested(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        for (code, month), n in sorted(self.code_month.items()):
            out.setdefault(code, {})[month] = n
        return out


# --------------------------------------------------------------- the pass ----


def previous_manifest() -> dict[str, Any]:
    return json.loads(MANIFEST_PATH.read_text()) if MANIFEST_PATH.exists() else {}


def convert_all(qs: list[pull.Quarter], receipts: dict, tally: Tally) -> dict:
    """One pass per archive; returns per-quarter Parquet facts."""
    before = previous_manifest().get("quarters", {})
    facts: dict[str, dict[str, Any]] = {}
    for i, qr in enumerate(qs, start=1):
        archive = pull.archive_path(qr)
        dest = pull.PARQUET_DIR / f"{qr.label}.parquet"
        on_row, close = tally.scan(qr)
        old = before.get(qr.label, {})
        reusable = (
            dest.exists()
            and old.get("archive_sha256") == receipts[qr.label]["archive_sha256"]
            and old.get("parser_version") == corpus.PARSER_VERSION
            and old.get("parquet_sha256") == sha256_file(dest)
        )
        started = datetime.now(UTC)
        if reusable:
            for row in q.read_articles(archive):
                on_row(row)
            info = {
                "rows": pq.ParquetFile(dest).metadata.num_rows,
                "bytes": dest.stat().st_size,
                "sha256": old["parquet_sha256"],
                "parser_version": corpus.PARSER_VERSION,
            }
        else:
            info = corpus.archive_to_parquet(archive, dest, on_row=on_row)
        close()
        facts[qr.label] = info
        took = (datetime.now(UTC) - started).total_seconds()
        print(
            f"  [{i}/{len(qs)}] {qr.label}: {info['rows']:,} rows, "
            f"{info['bytes'] / 1e6:,.0f} MB, "
            f"{'reused' if reusable else 'written'} in {took:.0f} s",
            flush=True,
        )
    return facts


# ----------------------------------------------------------------- reports ----


def reproducibility(tally: Tally) -> dict[str, Any]:
    """Check 6: per-code counts on the calibration windows, old pull vs new.

    The old windows were pulled with a de/fr language filter, so only de/fr
    rows of the new pull are compared. A code that was not in the old query has
    no old count and is listed apart, not compared.
    """
    old = json.loads(OLD_RECEIPTS.read_text())
    yaml_of = {}
    with OLD_QUERIES.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            yaml_of.setdefault(f"{r['date_from']}_{r['date_to']}", r["yaml_path"])
    days: set[str] = set()
    windows: dict[str, Any] = {}
    flagged: list[dict[str, Any]] = []
    for key, receipt in sorted(old.items()):
        a, b = (date.fromisoformat(d) for d in receipt["window"])
        span = [(a + timedelta(days=k)).isoformat() for k in range((b - a).days + 1)]
        days.update(span)
        old_query = yaml.safe_load((REPO_ROOT / yaml_of[key]).read_text())["query"]
        old_codes = set(old_query["sources"])
        if sorted(old_query.get("languages", [])) != ["de", "fr"]:
            raise ValueError(f"{key}: old query languages {old_query.get('languages')}")
        rows = {}
        for code in pull.CODES:
            new = sum(tally.code_day_defr.get((code, d), 0) for d in span)
            if code not in old_codes:
                rows[code] = {"old": None, "new": new, "note": "not in the old query"}
                continue
            before = receipt["by_medium"].get(code, 0)
            rel = (new - before) / before if before else (None if new == 0 else 1.0)
            rows[code] = {"old": before, "new": new, "diff": new - before, "rel": rel}
            if rel is not None and abs(rel) > REPRO_FLAG:
                flagged.append({"window": key, "code": code, **rows[code]})
        windows[key] = rows
    return {
        "n_windows": len(windows),
        "n_days": len(days),
        "languages_compared": ["de", "fr"],
        "threshold": REPRO_FLAG,
        "n_flagged": len(flagged),
        "flagged": flagged,
        "windows": windows,
    }


def splice_report(tally: Tally) -> dict[str, Any]:
    """Months where both codes appear; share of print heads found online that week."""
    nested = tally.nested()
    out = {}
    for print_code, online_code in SPLICES:
        p, o = nested.get(print_code, {}), nested.get(online_code, {})
        both = [m for m in COUNT_MONTHS if p.get(m, 0) and o.get(m, 0)]
        online_keys = set(tally.heads[online_code])
        by_year: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for (week, h), n in tally.heads[print_code].items():
            cell = by_year[week[:4]]
            cell[0] += n
            cell[1] += n if (week, h) in online_keys else 0
        total = sum(v[0] for v in by_year.values())
        matched = sum(v[1] for v in by_year.values())
        out[f"{print_code}>{online_code}"] = {
            "months_both_present": both,
            "print_rows_with_head": total,
            "print_rows_empty_head": tally.empty_heads[print_code],
            "print_heads_found_online_same_week": matched,
            "share": matched / total if total else None,
            "by_iso_year": {
                y: {"rows": v[0], "found": v[1], "share": v[1] / v[0] if v[0] else None}
                for y, v in sorted(by_year.items())
            },
        }
    return out


def ingestion_lag(tally: Tally) -> dict[str, Any]:
    nested = tally.nested()
    out = {}
    for code in pull.CODES:
        counts = nested.get(code, {})
        ref = median(counts.get(m, 0) for m in LAG_BEFORE)
        out[code] = {
            "median_previous_12": ref,
            "last_3": {
                m: {
                    "count": counts.get(m, 0),
                    "ratio": counts.get(m, 0) / ref if ref else None,
                }
                for m in LAG_LAST
            },
        }
    return out


def coverage_verdicts(tally: Tally) -> dict[str, Any]:
    nested = tally.nested()
    outlets = {}
    for r in outlet_rows():
        outlets[r["outlet"]] = {
            "rank": int(r["rank"]),
            "language": r["language"],
            "group": r["group"],
            "role": r["role"],
            **coverage.verdict(nested, r["codes"].split(">")),
        }
    return {
        "spec": "docs/continuous_pull_spec.md § 8",
        "test_period": [coverage.TEST_FROM, coverage.TEST_TO],
        "thresholds": {
            "min_median": coverage.MIN_MEDIAN,
            "local_median_months": 2 * coverage.HALF_WINDOW + 1,
            "min_window_months": coverage.MIN_WINDOW,
            "thin_ratio": coverage.THIN_RATIO,
            "fail_run_of": coverage.MAX_RUN,
            "max_thin": coverage.MAX_THIN,
        },
        "dates": "local calendar month of pubtime, as Swissdox filters",
        "outlets": outlets,
    }


def write_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")


# ------------------------------------------------------------------ remote ----


def object_path(label: str) -> str:
    return f"parquet/{label}.parquet"


def ensure_private_bucket(sb) -> None:
    existing = {b.id: b for b in sb.storage.list_buckets()}
    if BUCKET not in existing:
        sb.storage.create_bucket(BUCKET, options={"public": False})
        print(f"  created bucket {BUCKET!r}")
    elif existing[BUCKET].public:
        sb.storage.update_bucket(BUCKET, options={"public": False})
        print(f"  bucket {BUCKET!r} was public, set to private")
    bucket = sb.storage.get_bucket(BUCKET)
    assert bucket.public is False, f"bucket {BUCKET!r} is not private"


def storage_endpoint() -> tuple[str, dict[str, str]]:
    """The Storage REST base URL and auth headers, from .env only."""
    import os

    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SECRET_KEY")
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY must be set")
    base = f"{url.rstrip('/')}/storage/v1/object/{BUCKET}"
    return base, {"Authorization": f"Bearer {key}", "apikey": key}


def upload_and_verify(manifest: dict, checks: Checks) -> None:
    """Stream every object up, then stream it back and hash it on the fly.

    Plain HTTP/1.1 through `requests`, not the supabase client: storage3 forces
    HTTP/2 through httpx, which sent a 140 MB Parquet at ~1 Mbit/s with one CPU
    core saturated; the same file streamed over HTTP/1.1 went at ~145 Mbit/s.
    Files are streamed from disk, never read whole into memory.
    """
    import requests

    from mediapos.remote_inputs import client

    ensure_private_bucket(client())
    base, headers = storage_endpoint()
    objects = {
        object_path(label): (pull.PARQUET_DIR / f"{label}.parquet", f["parquet_sha256"])
        for label, f in manifest["quarters"].items()
    }
    objects[MANIFEST_OBJECT] = (MANIFEST_PATH, sha256_file(MANIFEST_PATH))
    for name, (path, _) in objects.items():
        kind = (
            "application/json" if name.endswith(".json") else "application/octet-stream"
        )
        size = path.stat().st_size
        with path.open("rb") as fh:
            resp = requests.post(
                f"{base}/{name}",
                data=fh,
                headers={
                    **headers,
                    "x-upsert": "true",
                    "Content-Type": kind,
                    "Content-Length": str(size),
                },
                timeout=3600,
            )
        if resp.status_code != 200:
            raise RuntimeError(
                f"upload {name}: HTTP {resp.status_code} {resp.text[:200]}"
            )
        print(f"  uploaded {BUCKET}/{name} ({size / 1e6:,.0f} MB)", flush=True)

    mismatched = []
    for name, (_, expected) in objects.items():
        digest = hashlib.sha256()
        with requests.get(
            f"{base}/{name}", headers=headers, stream=True, timeout=3600
        ) as resp:
            resp.raise_for_status()
            for chunk in resp.iter_content(chunk_size=1 << 20):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            mismatched.append(name)
        print(f"  verified {BUCKET}/{name}", flush=True)
    checks.record(
        "4c_storage_round_trip",
        not mismatched,
        f"{len(objects) - len(mismatched)}/{len(objects)} objects match their sha256"
        + (f"; mismatched {mismatched}" if mismatched else ""),
    )


def fill_tables(receipts: dict, manifest: dict, tally: Tally) -> None:
    from mediapos.remote_inputs import client

    sb = client()
    pulls = [
        {
            "quarter": label,
            "date_from": r["date_from"],
            "date_to": r["date_to"],
            "query_id": r["query_id"],
            "query_yaml": r["query_yaml"],
            "codes": r["codes"],
            "submitted_at": r["submitted_at"],
            "finished_on": r.get("finished_on"),
            "n_articles": r["n_articles"],
            "archive_bytes": r["archive_bytes"],
            "archive_sha256": r["archive_sha256"],
            "parquet_sha256": manifest["quarters"][label]["parquet_sha256"],
            "storage_path": f"{BUCKET}/{object_path(label)}",
            "git_commit": r["git_commit"],
        }
        for label, r in sorted(receipts.items())
    ]
    sb.table("corpus_pulls").upsert(pulls).execute()

    cells = [
        {
            "medium_code": code,
            "month": f"{month}-01",
            "n_articles": tally.code_month.get((code, month), 0),
            "n_chars": tally.chars.get((code, month), 0),
            "n_unique_ids": tally.unique_ids.get((code, month), 0),
            "quarter": pull.quarter_of_month(month),
        }
        for code in pull.CODES
        for month in COUNT_MONTHS
    ]
    for k in range(0, len(cells), UPSERT_BATCH):
        sb.table("outlet_month_counts").upsert(cells[k : k + UPSERT_BATCH]).execute()

    n_pulls = sb.table("corpus_pulls").select("*", count="exact", head=True)
    n_pulls = n_pulls.execute().count
    n_cells = sb.table("outlet_month_counts").select("*", count="exact", head=True)
    n_cells = n_cells.execute().count
    assert n_pulls == len(pulls), (n_pulls, len(pulls))
    assert n_cells == len(cells), (n_cells, len(cells))
    print(
        f"  corpus_pulls {n_pulls} rows, outlet_month_counts {n_cells} rows "
        f"({len(pull.CODES)} codes x {len(COUNT_MONTHS)} months, zeros included)"
    )


# -------------------------------------------------------------------- main ----


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="convert, check and write the reports; upload nothing",
    )
    args = parser.parse_args()

    qs = pull.quarters()
    labels = [qr.label for qr in qs]
    all_receipts = pull.load_receipts()
    receipts = {k: v for k, v in all_receipts.items() if v.get("state") == "done"}
    checks = Checks()
    print("Checks before the scan:")

    try:
        pull.check_codes()
        checks.record("1_codes", True, f"{len(pull.CODES)} codes in sources list")
    except ValueError as exc:
        checks.record("1_codes", False, str(exc))

    try:
        pull.check_contiguous(qs)
        recorded = [
            (receipts[lb]["date_from"], receipts[lb]["date_to"])
            for lb in labels
            if lb in receipts
        ]
        expected = [(qr.date_from.isoformat(), qr.date_to.isoformat()) for qr in qs]
        complete = sorted(receipts) == labels and recorded == expected
        missing = [lb for lb in labels if lb not in receipts]
        checks.record(
            "2_completeness",
            complete and len(qs) == pull.EXPECTED_N_QUARTERS,
            f"{len(receipts)}/{len(qs)} quarters done, "
            f"{qs[0].date_from} -> {qs[-1].date_to}, contiguous"
            + (f"; missing {missing}" if missing else ""),
        )
    except ValueError as exc:
        checks.record("2_completeness", False, str(exc))

    truncated = [lb for lb, r in receipts.items() if r["n_articles"] >= q.MAX_RESULTS]
    checks.record(
        "3_truncation",
        not truncated,
        f"max {max((r['n_articles'] for r in receipts.values()), default=0):,}"
        f" < maxResults {q.MAX_RESULTS:,}"
        + (f"; TRUNCATED {truncated}" if truncated else ""),
    )

    by_label = {qr.label: qr for qr in qs}
    bad_sha = [
        lb
        for lb, r in receipts.items()
        if lb not in by_label
        or not pull.receipt_valid(r, pull.archive_path(by_label[lb]))
    ]
    checks.record(
        "4a_archive_sha256",
        not bad_sha,
        f"{len(receipts) - len(bad_sha)}/{len(receipts)} archives match"
        + (f"; mismatched {bad_sha}" if bad_sha else ""),
    )

    if checks.failed:
        write_json(
            CHECKS_PATH,
            {
                "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "checks": checks.results,
            },
        )
        print(f"\nFAILED before the scan: {checks.failed}. Nothing converted.")
        return 1

    print("\nScan and convert (one pass per archive):")
    tally = Tally()
    facts = convert_all(qs, receipts, tally)

    print("\nChecks after the scan:")
    row_mismatch = {
        lb: {
            "receipt": receipts[lb]["n_articles"],
            "scanned": tally.per_quarter[lb]["rows_scanned"],
            "parquet": facts[lb]["rows"],
        }
        for lb in labels
        if not (
            receipts[lb]["n_articles"]
            == tally.per_quarter[lb]["rows_scanned"]
            == facts[lb]["rows"]
        )
    }
    total_rows = sum(f["rows"] for f in facts.values())
    checks.record(
        "4b_parquet_rows",
        not row_mismatch,
        f"{total_rows:,} rows; parquet == archive == receipt in "
        f"{len(labels) - len(row_mismatch)}/{len(labels)} quarters"
        + (f"; {row_mismatch}" if row_mismatch else ""),
    )

    oob = {
        lb: p["out_of_bounds_by_code"]
        for lb, p in tally.per_quarter.items()
        if p["out_of_bounds_by_code"]
    }
    checks.record(
        "5_bounds",
        not oob,
        f"{sum(sum(v.values()) for v in oob.values()):,} rows outside their "
        f"quarter (local date)" + (f": {oob}" if oob else ""),
    )

    repro = reproducibility(tally)
    checks.record(
        "6_reproducibility",
        True,
        f"{repro['n_windows']} windows, {repro['n_days']} days, de/fr rows: "
        f"{repro['n_flagged']} code x window differences above "
        f"{REPRO_FLAG:.0%}",
        hard=False,
    )
    checks.results["6_reproducibility"]["report"] = repro

    unexpected = sorted({c for (c, _) in tally.code_month} - set(pull.CODES))
    reports = {
        "codes_outside_the_23": unexpected,
        "repeated_ids_by_quarter": {
            lb: {k: p[k] for k in ("n_repeated_ids", "n_rows_of_repeated_ids")}
            for lb, p in tally.per_quarter.items()
        },
        "splices": splice_report(tally),
        "ingestion_lag": ingestion_lag(tally),
    }
    for name, value in reports.items():
        checks.record(
            name,
            True,
            value if name == "codes_outside_the_23" else "see report",
            hard=False,
        )

    commit = git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain", "--untracked-files=no", "--", "src", "scripts")
    write_json(
        CHECKS_PATH,
        {
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "git_commit": commit,
            "git_dirty_code": dirty.splitlines(),
            "dates": "local calendar date of pubtime, as Swissdox filters",
            "checks": checks.results,
            "reports": reports,
        },
    )
    print(f"  wrote {CHECKS_PATH}")
    if checks.failed:
        print(f"\nFAILED: {checks.failed}. No coverage verdict, nothing uploaded.")
        return 1

    cov = coverage_verdicts(tally)
    write_json(COVERAGE_PATH, cov)
    print(f"  wrote {COVERAGE_PATH}")
    print("\nCoverage verdict (§ 8):")
    for name, v in cov["outlets"].items():
        print(
            f"  {v['role']:7} {'+'.join(v['codes']):10} {v['verdict']:4}  "
            f"M={v['M']:>7,.0f}  thin={v['n_thin']}  run={v['longest_thin_run']}  "
            f"zeros={len(v['zero_months'])}  {name}"
            + (f"  FAILED {v['failed_rules']}" if v["failed_rules"] else "")
        )

    manifest = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": commit,
        "git_dirty_code": dirty.splitlines(),
        "spec": "docs/continuous_pull_spec.md",
        "pull_from": pull.PULL_FROM.isoformat(),
        "pull_until": pull.PULL_UNTIL.isoformat(),
        "codes": list(pull.CODES),
        "bucket": BUCKET,
        "parser_version": corpus.PARSER_VERSION,
        "n_articles": total_rows,
        "archive_bytes": sum(r["archive_bytes"] for r in receipts.values()),
        "parquet_bytes": sum(f["bytes"] for f in facts.values()),
        "quarters": {
            lb: {
                "date_from": receipts[lb]["date_from"],
                "date_to": receipts[lb]["date_to"],
                "query_id": receipts[lb]["query_id"],
                "n_articles": receipts[lb]["n_articles"],
                "archive_bytes": receipts[lb]["archive_bytes"],
                "archive_sha256": receipts[lb]["archive_sha256"],
                "parquet_rows": facts[lb]["rows"],
                "parquet_bytes": facts[lb]["bytes"],
                "parquet_sha256": facts[lb]["sha256"],
                "parser_version": facts[lb]["parser_version"],
                "storage_path": f"{BUCKET}/{object_path(lb)}",
            }
            for lb in labels
        },
    }
    write_json(MANIFEST_PATH, manifest)
    print(f"  wrote {MANIFEST_PATH}")
    if dirty:
        print(f"  WARNING: uncommitted code changes: {dirty.splitlines()}")

    if args.dry_run:
        print("\nDry run: nothing uploaded, no table written.")
        return 0

    print("\nUpload to Storage:")
    upload_and_verify(manifest, checks)
    payload = json.loads(CHECKS_PATH.read_text())
    payload["checks"] = checks.results
    write_json(CHECKS_PATH, payload)
    if checks.failed:
        print(f"\nFAILED: {checks.failed}. Tables not written.")
        return 1
    print("\nTables:")
    fill_tables(receipts, manifest, tally)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
