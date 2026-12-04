"""The inputs of the relevance-method test (A-631, DE), as stored in Supabase.

The test runs in a remote session with no local `data/`. Its single input,
every A-631 German article that names the initiative, with Haiku's old label
and the hand-review verdict, sits in the private `tone-inputs` bucket.
`fetch_relevance_test_inputs` refuses a file whose sha256 differs from the
manifest. Spec: `docs/relevance_method_test_spec.md`.
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from .manifest import sha256_file
from .remote_inputs import BUCKET, InputMismatchError, client

PREFIX = "a631_relevance_test"
DATA_FILE = "articles.parquet"
MANIFEST_FILE = "manifest.json"


def object_path(name: str) -> str:
    return f"{PREFIX}/{name}"


def fetch_relevance_test_inputs(dest: Path) -> tuple[pd.DataFrame, dict]:
    """Download the articles into `dest`, check hash and row count, return both.

    Raises InputMismatchError on a hash or row-count mismatch.
    """
    dest.mkdir(parents=True, exist_ok=True)
    storage = client().storage.from_(BUCKET)
    (dest / MANIFEST_FILE).write_bytes(storage.download(object_path(MANIFEST_FILE)))
    manifest = json.loads((dest / MANIFEST_FILE).read_text())

    path = dest / DATA_FILE
    path.write_bytes(storage.download(object_path(DATA_FILE)))
    expected = manifest["files"][DATA_FILE]["sha256"]
    if (actual := sha256_file(path)) != expected:
        raise InputMismatchError(f"{DATA_FILE}: sha256 {actual} != manifest {expected}")
    articles = pd.read_parquet(path)
    if len(articles) != manifest["files"][DATA_FILE]["rows"]:
        raise InputMismatchError(f"{DATA_FILE}: {len(articles)} rows != manifest")
    return articles, manifest
