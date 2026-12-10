"""The inputs of the A-631 LLM tone run, as stored in Supabase Storage.

The tone run executes in a remote session that clones the repo but has no
local `data/`. It fetches its inputs from a private bucket with
`fetch_tone_inputs`, which refuses any file whose sha256 differs from the
manifest and re-checks that every mention span still points at its text.

Only `SUPABASE_URL` and `SUPABASE_SECRET_KEY` are read here: they are the only
credentials the remote run has. The direct Postgres connection string is for
applying migrations from a local machine and never appears in this module.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv
from supabase import Client, create_client

from .manifest import sha256_file

BUCKET = "tone-inputs"
PREFIX = "a631_de"
DATA_FILES = ("articles.parquet", "mentions.parquet", "entities.parquet")
MANIFEST_FILE = "manifest.json"


class InputMismatchError(ValueError):
    """A fetched file does not match the manifest, or its spans are misaligned."""


def client() -> Client:
    """A Supabase client authenticated with the secret key."""
    load_dotenv()
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SECRET_KEY")
    if not url or not key:
        raise RuntimeError("SUPABASE_URL and SUPABASE_SECRET_KEY must be set")
    return create_client(url, key)


def object_path(name: str) -> str:
    return f"{PREFIX}/{name}"


def misaligned_spans(articles: pd.DataFrame, mentions: pd.DataFrame) -> pd.DataFrame:
    """The mentions whose `text[start:end]` is not the mention string."""
    text = mentions["id"].map(articles.set_index("id")["text"])
    found = [
        t[s:e] if isinstance(t, str) else None
        for t, s, e in zip(text, mentions["start"], mentions["end"], strict=True)
    ]
    return mentions[pd.Series(found, index=mentions.index) != mentions["mention"]]


def ensure_private_bucket(bucket: str) -> None:
    """Create `bucket` private if missing, make it private if it is public."""
    sb = client()
    existing = {b.id: b for b in sb.storage.list_buckets()}
    if bucket not in existing:
        sb.storage.create_bucket(bucket, options={"public": False})
    elif existing[bucket].public:
        sb.storage.update_bucket(bucket, options={"public": False})
    if sb.storage.get_bucket(bucket).public is not False:
        raise InputMismatchError(f"bucket {bucket!r} is not private")


def fetch_inputs(bucket: str, prefix: str, files: tuple[str, ...], dest: Path) -> dict:
    """Download `prefix/manifest.json` and `files` from `bucket` into `dest`.

    Every file must match the manifest's sha256 and, for a parquet file, its
    row count. Returns the manifest. Raises InputMismatchError otherwise.
    """
    dest.mkdir(parents=True, exist_ok=True)
    storage = client().storage.from_(bucket)
    (dest / MANIFEST_FILE).write_bytes(storage.download(f"{prefix}/{MANIFEST_FILE}"))
    manifest = json.loads((dest / MANIFEST_FILE).read_text())
    for name in files:
        path = dest / name
        path.write_bytes(storage.download(f"{prefix}/{name}"))
        expected = manifest["files"][name]["sha256"]
        actual = sha256_file(path)
        if actual != expected:
            raise InputMismatchError(f"{name}: sha256 {actual} != manifest {expected}")
        if name.endswith(".parquet"):
            rows = len(pd.read_parquet(path))
            if rows != manifest["files"][name]["rows"]:
                raise InputMismatchError(f"{name}: {rows} rows != manifest")
    return manifest


def fetch_tone_inputs(dest: Path) -> dict:
    """Download the A-631 tone inputs into `dest`, check them, and return the manifest.

    Raises InputMismatchError on a hash, row-count or span mismatch.
    """
    manifest = fetch_inputs(BUCKET, PREFIX, DATA_FILES, dest)
    articles = pd.read_parquet(dest / "articles.parquet")
    mentions = pd.read_parquet(dest / "mentions.parquet")
    bad = misaligned_spans(articles, mentions)
    if len(bad):
        raise InputMismatchError(f"{len(bad)} mention spans do not match their text")
    return manifest
