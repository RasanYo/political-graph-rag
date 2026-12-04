"""The continuous Swissdox pull: quarters, codes, receipts, and measuring an archive.

Reference: docs/continuous_pull_spec.md. Every article of the outlet set,
2017-01-01 -> PULL_UNTIL, no topic filter, one query per calendar quarter.

Dates. Swissdox delivers `pubtime` in local time with its offset
("2020-09-16 09:31:06+02"), and its `dates` filter selects on that LOCAL date:
on the calibration window 2020-08-28 -> 2020-10-11 the local dates of all
87,403 rows fall exactly inside the bounds. Converted to UTC, an article
published at 00:31 on 1 January is dated 31 December and would look out of its
quarter. Everything here that assigns a row to a day, a month or a quarter
therefore uses the local date as delivered (`local_date`). The Parquet copy
stores `pubtime` as a UTC timestamp, as the spec says, for ordering only.

Nothing in this module prints or stores article text: measurements are counts,
codes, dates and hashes.
"""

from __future__ import annotations

import csv
import json
import os
import subprocess
from collections import Counter
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import queries as q
from .config import DATA_OUT, DATA_RAW, REPO_ROOT

# Fixed constants, not "today": a rerun must reproduce the counts.
PULL_FROM = date(2017, 1, 1)
# Moved from 2026-11-30 on 2026-12-04 so the window of the last voting day
# (2026-11-29, J-56..J+3, docs/vote_filter_spec.md) is whole. Spec section 1.
PULL_UNTIL = date(2026, 12, 2)

OUTLETS_CSV = DATA_OUT / "outlets.csv"
SOURCE_LIST = DATA_RAW / "swissdox" / "swissdox_sources.json"
ARCHIVE_DIR = REPO_ROOT / "data" / "corpus" / "continuous"
PARQUET_DIR = REPO_ROOT / "data" / "corpus" / "parquet"
RECEIPTS = DATA_OUT / "continuous_pull_receipts.json"

EXPECTED_N_CODES = 23
EXPECTED_N_QUARTERS = 40
EXPIRATION_DAYS = 60
NAME_PREFIX = "mediapos-cont-"


def outlet_codes(path: Path = OUTLETS_CSV) -> tuple[str, ...]:
    """Every Swissdox code of the outlet set, in outlets.csv order.

    A spliced outlet ("TLM>NNTLM") contributes both codes. Core, reserves and
    the check outlet are all pulled, so a replacement never needs a second pull
    made on a different date.
    """
    with path.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    codes = [c.strip() for row in rows for c in row["codes"].split(">")]
    repeated = sorted(c for c, n in Counter(codes).items() if n > 1)
    if repeated:
        raise ValueError(f"{path.name}: codes listed twice: {repeated}")
    return tuple(codes)


# The one constant holding the code list. Read, never retyped.
CODES: tuple[str, ...] = outlet_codes()


def check_codes(
    codes: tuple[str, ...] = CODES, source_list: Path = SOURCE_LIST
) -> list[str]:
    """Raise unless every code is in swissdox_sources.json and there are 23.

    An unknown code passes server-side validation silently and drops the outlet
    from the pull, so this runs before any submit. Returns the codes checked.
    """
    if len(codes) != EXPECTED_N_CODES:
        raise ValueError(f"{len(codes)} codes, expected {EXPECTED_N_CODES}: {codes}")
    _, missing = q.check_sources(source_list, codes)
    if missing:
        raise ValueError(f"codes absent from {source_list.name}: {missing}")
    return list(codes)


# ---------------------------------------------------------------- quarters ----


@dataclass(frozen=True)
class Quarter:
    year: int
    n: int
    date_from: date
    date_to: date  # inclusive; the last quarter is cut at PULL_UNTIL

    @property
    def label(self) -> str:
        return f"{self.year}Q{self.n}"

    @property
    def name(self) -> str:
        # Swissdox query names are unique per account. A quarter cut short by
        # PULL_UNTIL carries its end date, so moving the bound gives a new name.
        natural_end = quarter_start(*_next(self.year, self.n)) - timedelta(days=1)
        if self.date_to != natural_end:
            return f"{NAME_PREFIX}{self.label}-until{self.date_to:%Y%m%d}"
        return f"{NAME_PREFIX}{self.label}"

    def contains(self, day: date) -> bool:
        return self.date_from <= day <= self.date_to


def _next(year: int, n: int) -> tuple[int, int]:
    return (year + 1, 1) if n == 4 else (year, n + 1)


def quarter_start(year: int, n: int) -> date:
    return date(year, 3 * (n - 1) + 1, 1)


def quarters(start: date = PULL_FROM, until: date = PULL_UNTIL) -> list[Quarter]:
    """Calendar quarters from `start` (a quarter's first day) to `until`."""
    if start.day != 1 or start.month not in (1, 4, 7, 10):
        raise ValueError(f"{start} is not the first day of a quarter")
    out: list[Quarter] = []
    year, n = start.year, (start.month - 1) // 3 + 1
    while quarter_start(year, n) <= until:
        next_year, next_n = (year + 1, 1) if n == 4 else (year, n + 1)
        end = quarter_start(next_year, next_n) - timedelta(days=1)
        out.append(Quarter(year, n, quarter_start(year, n), min(end, until)))
        year, n = next_year, next_n
    return out


def check_contiguous(
    qs: list[Quarter], start: date = PULL_FROM, until: date = PULL_UNTIL
) -> None:
    """Raise unless `qs` tiles start..until with no gap and no overlap."""
    if not qs:
        raise ValueError("no quarters")
    if qs[0].date_from != start or qs[-1].date_to != until:
        raise ValueError(
            f"span {qs[0].date_from}..{qs[-1].date_to} != {start}..{until}"
        )
    for prev, nxt in zip(qs, qs[1:], strict=False):
        if prev.date_from > prev.date_to:
            raise ValueError(f"{prev.label}: empty range")
        if nxt.date_from != prev.date_to + timedelta(days=1):
            raise ValueError(f"gap or overlap between {prev.label} and {nxt.label}")


def quarter_of_month(month: str) -> str:
    """'2017-05' -> '2017Q2'."""
    year, mon = int(month[:4]), int(month[5:7])
    return f"{year}Q{(mon - 1) // 3 + 1}"


def months(first: str, last: str) -> list[str]:
    """Inclusive list of 'YYYY-MM' keys."""
    out, (y, m) = [], (int(first[:4]), int(first[5:7]))
    while f"{y:04d}-{m:02d}" <= last:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# ----------------------------------------------------------------- queries ----


def quarter_query(qr: Quarter, codes: tuple[str, ...] = CODES) -> str:
    """The YAML for one quarter: all codes, no language/doctype/content filter."""
    return q.build_query(
        date_from=qr.date_from, date_to=qr.date_to, sources=codes, languages=None
    )


def check_query(yaml_text: str, qr: Quarter, codes: tuple[str, ...] = CODES) -> None:
    """Raise unless the YAML is exactly what the spec asks for."""
    import yaml

    doc = yaml.safe_load(yaml_text)
    query, result = doc["query"], doc["result"]
    unexpected = set(query) - {"sources", "dates"}
    if unexpected:
        raise ValueError(f"{qr.label}: unexpected filters {sorted(unexpected)}")
    if tuple(query["sources"]) != codes:
        raise ValueError(f"{qr.label}: sources differ from CODES")
    bounds = [(str(d["from"]), str(d["to"])) for d in query["dates"]]
    if bounds != [(qr.date_from.isoformat(), qr.date_to.isoformat())]:
        raise ValueError(f"{qr.label}: dates {bounds}")
    if result["maxResults"] != q.MAX_RESULTS or tuple(result["columns"]) != q.COLUMNS:
        raise ValueError(f"{qr.label}: result block is not maxResults + 16 columns")


def git_commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


# ---------------------------------------------------------------- receipts ----


def archive_path(qr: Quarter) -> Path:
    return ARCHIVE_DIR / f"{qr.label}.tsv.xz"


def load_receipts(path: Path = RECEIPTS) -> dict[str, dict[str, Any]]:
    return json.loads(path.read_text()) if path.exists() else {}


def save_receipts(receipts: dict[str, dict[str, Any]], path: Path = RECEIPTS) -> None:
    """Write atomically: a crash mid-write must not lose earlier quarters."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    ordered = dict(sorted(receipts.items()))
    tmp.write_text(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def receipt_valid(receipt: dict[str, Any] | None, path: Path) -> bool:
    """A finished quarter whose archive is on disk with the recorded sha256."""
    from .manifest import sha256_file

    return (
        receipt is not None
        and receipt.get("state") == "done"
        and path.exists()
        and sha256_file(path) == receipt.get("archive_sha256")
    )


# --------------------------------------------------------------- measuring ----


def local_date(pubtime: str) -> date:
    """The local calendar date of a Swissdox `pubtime`, the one its filter uses."""
    return date.fromisoformat(pubtime[:10])


def measure_archive(path: Path, qr: Quarter | None = None) -> dict[str, Any]:
    """Stream one archive and count it. Counts only; no text leaves this function.

    Returns rows, per code x month (local), per language, per doctype, the
    local-date range, codes outside CODES, repeated ids, and -- given the
    quarter -- rows whose local date falls outside it, by code.
    """
    n = 0
    by_code_month: Counter[tuple[str, str]] = Counter()
    by_language: Counter[str] = Counter()
    by_doctype: Counter[str] = Counter()
    ids: Counter[str] = Counter()
    out_of_bounds: Counter[str] = Counter()
    first: date | None = None
    last: date | None = None
    for row in q.read_articles(path):
        n += 1
        day = local_date(row["pubtime"])
        code = row["medium_code"]
        by_code_month[(code, day.isoformat()[:7])] += 1
        by_language[row["language"]] += 1
        by_doctype[row["doctype"]] += 1
        ids[row["id"]] += 1
        first = day if first is None or day < first else first
        last = day if last is None or day > last else last
        if qr is not None and not qr.contains(day):
            out_of_bounds[code] += 1

    nested: dict[str, dict[str, int]] = {}
    for (code, month), count in sorted(by_code_month.items()):
        nested.setdefault(code, {})[month] = count
    present = set(nested)
    repeated = [c for c in ids.values() if c > 1]
    return {
        "n_articles": n,
        "by_code_month": nested,
        "by_language": dict(by_language.most_common()),
        "by_doctype": dict(by_doctype.most_common()),
        "local_date_min": first.isoformat() if first else None,
        "local_date_max": last.isoformat() if last else None,
        "codes_absent": [c for c in CODES if c not in present],
        "codes_unexpected": sorted(present - set(CODES)),
        "n_ids": len(ids),
        "n_repeated_ids": len(repeated),
        "n_rows_of_repeated_ids": sum(repeated),
        "out_of_bounds_by_code": dict(out_of_bounds.most_common()),
    }
