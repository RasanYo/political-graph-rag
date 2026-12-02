"""Build, check and upload the inputs of the A-631 LLM tone run (DE).

    .venv/bin/python scripts/06_upload_tone_inputs.py [--dry-run]

The tone run executes remotely and has no local `data/`, so its inputs go to a
private Supabase Storage bucket. Three parquet files and a manifest are staged
in data/interim/supabase_upload/a631_de/ (gitignored: the articles hold
licensed text). Every check is a hard assert and runs before anything is
uploaded. After the upload, each file is downloaded back and its sha256 is
compared to the manifest.

`--dry-run` stops after staging and checking.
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
from mediapos.linking import ENTITIES_FILE, MENTIONS_FILE
from mediapos.manifest import sha256_file
from mediapos.preprocess import event_archive, vote_articles
from mediapos.relevance import add_labels, kept_articles, load_review
from mediapos.remote_inputs import (
    BUCKET,
    DATA_FILES,
    MANIFEST_FILE,
    PREFIX,
    client,
    misaligned_spans,
    object_path,
)

EVENT, LANGUAGE = "A-631", "de"
STAGING = DATA_INTERIM / "supabase_upload" / PREFIX
EXPECTED_ROWS = {
    "articles.parquet": 343,
    "mentions.parquet": 9_139,
    "entities.parquet": 621,
}

ARTICLE_COLUMNS = [
    "id",
    "medium_code",
    "medium_name",
    "pubtime",
    "head",
    "subhead",
    "text",
]
MENTION_COLUMNS = [
    "id", "start", "end", "mention", "actor", "entity", "qid", "status",
    "resolved_from", "filled",
]  # fmt: skip
ENTITY_COLUMNS = [
    "entity",
    "label",
    "description",
    "qid",
    "mentions",
    "articles",
    "kind",
]
KINDS = {"P:": "person", "O:": "organization"}


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def entity_kind(actors: list[str]) -> str:
    """`person` or `organization` from the actor prefixes; `mixed` if both."""
    prefixes = {a[:2] for a in actors}
    unknown = prefixes - KINDS.keys()
    assert not unknown, f"unknown actor prefixes {unknown} in {actors}"
    return KINDS[prefixes.pop()] if len(prefixes) == 1 else "mixed"


def build() -> tuple[dict[str, pd.DataFrame], list[dict]]:
    _, _, archive = event_archive(EVENT)
    articles = kept_articles(
        add_labels(vote_articles(archive, LANGUAGE)), load_review()
    )
    mentions = pd.read_parquet(MENTIONS_FILE)
    entities = pd.read_parquet(ENTITIES_FILE)
    entities["kind"] = entities["actors"].map(lambda a: entity_kind(list(a)))
    mixed = entities.loc[entities["kind"] == "mixed", ["entity", "label", "actors"]]
    mixed_rows = [
        {"entity": r.entity, "label": r.label, "actors": list(r.actors)}
        for r in mixed.itertuples()
    ]
    frames = {
        "articles.parquet": articles[ARTICLE_COLUMNS].reset_index(drop=True),
        "mentions.parquet": mentions[MENTION_COLUMNS].reset_index(drop=True),
        "entities.parquet": entities[ENTITY_COLUMNS].reset_index(drop=True),
    }
    return frames, mixed_rows


def check(frames: dict[str, pd.DataFrame]) -> dict[str, dict]:
    """Run every check, print it, and fail on the first that does not hold."""
    articles = frames["articles.parquet"]
    mentions = frames["mentions.parquet"]
    entities = frames["entities.parquet"]
    results: dict[str, dict] = {}

    def record(name: str, passed: bool, detail: object) -> None:
        results[name] = {"passed": bool(passed), "detail": detail}
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        assert passed, f"check failed: {name}"

    counts = {name: len(frame) for name, frame in frames.items()}
    record("row_counts", counts == EXPECTED_ROWS, counts)

    orphan_mentions = ~mentions["id"].isin(articles["id"])
    record(
        "mention_ids_in_articles",
        not orphan_mentions.any(),
        f"{int(orphan_mentions.sum())} mentions without an article",
    )

    bad = misaligned_spans(articles, mentions)
    record(
        "span_alignment",
        bad.empty,
        f"{len(mentions) - len(bad):,}/{len(mentions):,} spans match text[start:end]",
    )

    orphan_entities = ~mentions["entity"].isin(entities["entity"])
    record(
        "mention_entities_in_entities",
        not orphan_entities.any(),
        f"{int(orphan_entities.sum())} mentions without an entity",
    )

    dup_articles = int(articles["id"].duplicated().sum())
    dup_entities = int(entities["entity"].duplicated().sum())
    record(
        "no_duplicate_keys",
        dup_articles == 0 and dup_entities == 0,
        f"{dup_articles} duplicate article ids, {dup_entities} duplicate entities",
    )
    return results


def stage(frames: dict[str, pd.DataFrame], checks: dict, mixed: list[dict]) -> dict:
    STAGING.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, frame in frames.items():
        path = STAGING / name
        frame.to_parquet(path, index=False)
        files[name] = {
            "sha256": sha256_file(path),
            "rows": len(frame),
            "columns": list(frame.columns),
        }
    dirty = git("status", "--porcelain", "--untracked-files=no", "--", "src", "scripts")
    manifest = {
        "event": EVENT,
        "language": LANGUAGE,
        "bucket": BUCKET,
        "prefix": PREFIX,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty_code": dirty.splitlines(),
        "files": files,
        "entity_kinds": frames["entities.parquet"]["kind"].value_counts().to_dict(),
        "mixed_kind_entities": mixed,
        "checks": checks,
    }
    (STAGING / MANIFEST_FILE).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False)
    )
    return manifest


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
    print(f"  bucket {BUCKET!r}: public={bucket.public}")


def upload(manifest: dict) -> None:
    sb = client()
    ensure_private_bucket(sb)
    storage = sb.storage.from_(BUCKET)
    for name in (*DATA_FILES, MANIFEST_FILE):
        content_type = (
            "application/json" if name.endswith(".json") else "application/octet-stream"
        )
        storage.upload(
            object_path(name),
            (STAGING / name).read_bytes(),
            file_options={"upsert": "true", "content-type": content_type},
        )
        print(f"  uploaded {BUCKET}/{object_path(name)}")

    print("Round trip:")
    with tempfile.TemporaryDirectory() as tmp:
        for name in (*DATA_FILES, MANIFEST_FILE):
            path = Path(tmp) / name
            path.write_bytes(storage.download(object_path(name)))
            expected = (
                manifest["files"][name]["sha256"]
                if name in manifest["files"]
                else sha256_file(STAGING / name)
            )
            actual = sha256_file(path)
            print(
                f"  [{'PASS' if actual == expected else 'FAIL'}] {name}: {actual[:16]}…"
            )
            assert actual == expected, f"round trip mismatch for {name}"


def main() -> None:
    dry_run = "--dry-run" in sys.argv[1:]
    frames, mixed = build()
    print("Checks:")
    checks = check(frames)
    kinds = frames["entities.parquet"]["kind"].value_counts().to_dict()
    print(f"Entity kinds: {kinds}")
    for m in mixed:
        print(f"  mixed: {m['entity']} ({m['label']}): {m['actors']}")
    manifest = stage(frames, checks, mixed)
    where, commit = STAGING.relative_to(REPO_ROOT), manifest["git_commit"][:7]
    print(f"Staged in {where} at commit {commit}")
    if manifest["git_dirty_code"]:
        print(f"  WARNING: uncommitted code changes: {manifest['git_dirty_code']}")
    for name, info in manifest["files"].items():
        print(f"  {name}: {info['rows']:,} rows, sha256 {info['sha256'][:16]}…")
    if dry_run:
        print("Dry run: nothing uploaded.")
        return
    print("Upload:")
    upload(manifest)


if __name__ == "__main__":
    main()
