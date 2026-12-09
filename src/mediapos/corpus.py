"""A quarterly Swissdox archive (.tsv.xz) to one zstd Parquet file, in chunks.

Reference: docs/continuous_pull_spec.md, section 6. One row per Swissdox row,
nothing dropped -- `id` is not unique in Swissdox output, and every version is
kept. Columns: the 15 metadata columns as delivered (`content` excluded), with
`pubtime` parsed to a UTC timestamp and `char_count` to an integer; then
`body`, `captions`, `boxes`, `notes` from `preprocess.split_content`; then
`parser_version`. The raw XML stays in the archive, so re-parsing never needs a
new pull.

Memory: the archive is streamed and written CHUNK_ROWS rows at a time, one
Parquet row group per chunk. A quarter (~94 k articles) is never held whole.
"""

from __future__ import annotations

import hashlib
import inspect
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from . import preprocess
from . import queries as q
from .manifest import sha256_file

META_COLUMNS = tuple(c for c in q.COLUMNS if c != "content")
TEXT_COLUMNS = ("body", "captions", "boxes", "notes")
CHUNK_ROWS = 10_000


def _parser_version() -> str:
    """Changes whenever the parsing code or its tag tables change."""
    parts = [
        inspect.getsource(f)
        for f in (preprocess.element, preprocess.to_text, preprocess.split_content)
    ]
    parts += [
        repr(preprocess.SIDE_COLUMNS),
        repr(preprocess.DROPPED),
        preprocess.LINE_BREAK.pattern,
        preprocess.ANY_TAG.pattern,
    ]
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()[:12]
    return f"split_content@{digest}"


PARSER_VERSION = _parser_version()

SCHEMA = pa.schema(
    [
        pa.field(
            c,
            pa.timestamp("us", tz="UTC")
            if c == "pubtime"
            else pa.int64()
            if c == "char_count"
            else pa.string(),
        )
        for c in META_COLUMNS
    ]
    + [pa.field(c, pa.string()) for c in TEXT_COLUMNS]
    + [pa.field("parser_version", pa.string())]
)


def parse_pubtime(value: str) -> datetime:
    """'2020-09-16 09:31:06+02' -> an aware UTC datetime."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"pubtime without offset: {value!r}")
    return parsed.astimezone(UTC)


def archive_to_parquet(
    archive: Path,
    dest: Path,
    *,
    on_row: Callable[[dict[str, str]], None] | None = None,
    chunk_rows: int = CHUNK_ROWS,
) -> dict[str, Any]:
    """Convert one archive; return rows, bytes and sha256 of the Parquet file.

    `on_row`, if given, sees every raw row (content included) in the same pass,
    so callers can count without reading the archive twice. It must not keep
    or print text. The file is written to `<dest>.part` and renamed only when
    complete, so a crash never leaves a truncated file under the final name.
    """
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    n_rows = 0
    buffer: dict[str, list] = {f.name: [] for f in SCHEMA}

    def flush(writer: pq.ParquetWriter) -> None:
        if buffer["id"]:
            writer.write_table(pa.Table.from_pydict(buffer, schema=SCHEMA))
            for column in buffer.values():
                column.clear()

    with pq.ParquetWriter(part, SCHEMA, compression="zstd") as writer:
        for row in q.read_articles(archive):
            if on_row is not None:
                on_row(row)
            for c in META_COLUMNS:
                buffer[c].append(row[c])
            buffer["pubtime"][-1] = parse_pubtime(row["pubtime"])
            buffer["char_count"][-1] = int(row["char_count"])
            for c, text in preprocess.split_content(row["content"]).items():
                buffer[c].append(text)
            buffer["parser_version"].append(PARSER_VERSION)
            n_rows += 1
            if len(buffer["id"]) >= chunk_rows:
                flush(writer)
        flush(writer)

    written = pq.ParquetFile(part).metadata.num_rows
    if written != n_rows:
        raise RuntimeError(f"{dest.name}: wrote {written} rows, read {n_rows}")
    os.replace(part, dest)
    return {
        "rows": n_rows,
        "bytes": dest.stat().st_size,
        "sha256": sha256_file(dest),
        "parser_version": PARSER_VERSION,
    }
