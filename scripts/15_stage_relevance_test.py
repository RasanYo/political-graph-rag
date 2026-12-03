"""Stage and upload the inputs of the relevance-method test (A-631, DE).

    .venv/bin/python scripts/15_stage_relevance_test.py [--dry-run]

The test runs remotely, without local `data/`. Its input is every A-631 German
article the regex names (1,086), with Haiku's old 4,000-character label and the
hand-review tier and action for the 473 Haiku kept. Staged in
data/interim/supabase_upload/a631_relevance_test/ (gitignored: licensed text),
checked with hard asserts, uploaded to the private bucket, read back and
compared by sha256. Spec: docs/relevance_method_test_spec.md.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from mediapos.config import DATA_INTERIM, REPO_ROOT
from mediapos.manifest import sha256_file
from mediapos.preprocess import event_archive, vote_articles
from mediapos.relevance import PROMPT_SHA, add_labels, load_review
from mediapos.relevance_test_inputs import DATA_FILE, MANIFEST_FILE, PREFIX, object_path
from mediapos.remote_inputs import BUCKET, client

EVENT, LANGUAGE = "A-631", "de"
STAGING = DATA_INTERIM / "supabase_upload" / PREFIX
COLUMNS = [
    "id", "medium_code", "medium_name", "pubtime", "rubric", "doctype",
    "char_count", "head", "subhead", "body", "captions", "boxes", "text",
    "n_vote_mentions", "vote_in_head", "haiku_label", "tier", "action",
]  # fmt: skip
EXPECTED = {"rows": 1_086, "reviewed": 473, "keep": 343, "remove": 130}


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def build() -> pd.DataFrame:
    _, _, archive = event_archive(EVENT)
    vote = add_labels(vote_articles(archive, LANGUAGE)).rename(
        columns={"relevance": "haiku_label"}
    )
    review = load_review()[["id", "tier", "action"]]
    return vote.merge(review, on="id", how="left")[COLUMNS]


def check(frame: pd.DataFrame) -> dict[str, dict]:
    results: dict[str, dict] = {}

    def record(name: str, passed: bool, detail: object) -> None:
        results[name] = {"passed": bool(passed), "detail": detail}
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        assert passed, f"check failed: {name}"

    counts = {
        "rows": len(frame),
        "reviewed": int(frame["action"].notna().sum()),
        "keep": int((frame["action"] == "keep").sum()),
        "remove": int((frame["action"] == "remove").sum()),
    }
    record("counts", counts == EXPECTED, counts)
    record("unique_ids", not frame["id"].duplicated().any(), "no duplicate id")
    reviewed_are_related = frame.loc[frame["action"].notna(), "haiku_label"]
    unreviewed_are_not = frame.loc[frame["action"].isna(), "haiku_label"]
    record(
        "review_covers_exactly_haiku_related",
        (reviewed_are_related == "related").all()
        and (unreviewed_are_not == "not_related").all(),
        "reviewed ⇔ haiku_label == related",
    )
    record("text_non_empty", (frame["text"].str.len() > 0).all(), "every text set")
    return results


def stage(frame: pd.DataFrame, checks: dict) -> dict:
    STAGING.mkdir(parents=True, exist_ok=True)
    path = STAGING / DATA_FILE
    frame.to_parquet(path, index=False)
    dirty = git("status", "--porcelain", "--untracked-files=no", "--", "src", "scripts")
    manifest = {
        "event": EVENT,
        "language": LANGUAGE,
        "bucket": BUCKET,
        "prefix": PREFIX,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty_code": dirty.splitlines(),
        "haiku_prompt_sha": PROMPT_SHA,
        "files": {
            DATA_FILE: {
                "sha256": sha256_file(path),
                "rows": len(frame),
                "columns": list(frame.columns),
            }
        },
        "tiers": frame["tier"].value_counts().to_dict(),
        "checks": checks,
    }
    (STAGING / MANIFEST_FILE).write_text(json.dumps(manifest, indent=2))
    return manifest


def upload(manifest: dict) -> None:
    sb = client()
    bucket = sb.storage.get_bucket(BUCKET)
    assert bucket.public is False, f"bucket {BUCKET!r} is not private"
    storage = sb.storage.from_(BUCKET)
    for name, ctype in (
        (DATA_FILE, "application/octet-stream"),
        (MANIFEST_FILE, "application/json"),
    ):
        storage.upload(
            object_path(name),
            (STAGING / name).read_bytes(),
            file_options={"upsert": "true", "content-type": ctype},
        )
        print(f"  uploaded {BUCKET}/{object_path(name)}")
    with tempfile.TemporaryDirectory() as tmp:
        for name in (DATA_FILE, MANIFEST_FILE):
            back = Path(tmp) / name
            back.write_bytes(storage.download(object_path(name)))
            same = sha256_file(back) == sha256_file(STAGING / name)
            print(f"  [{'PASS' if same else 'FAIL'}] round trip {name}")
            assert same, f"round trip mismatch for {name}"


def main() -> None:
    frame = build()
    print("Checks:")
    manifest = stage(frame, check(frame))
    print(f"Staged at commit {manifest['git_commit'][:7]}, tiers {manifest['tiers']}")
    if manifest["git_dirty_code"]:
        print(f"  WARNING: uncommitted code changes: {manifest['git_dirty_code']}")
    if "--dry-run" in sys.argv[1:]:
        print("Dry run: nothing uploaded.")
        return
    print("Upload:")
    upload(manifest)


if __name__ == "__main__":
    main()
