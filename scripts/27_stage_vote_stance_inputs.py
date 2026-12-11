"""Build, check and upload the inputs of the 2021 vote-stance run (P0).

    .venv/bin/python scripts/27_stage_vote_stance_inputs.py [--dry-run]

Spec: docs/vote_stance_spec.md § 2. The run executes in a cloud session with
no local `data/`, so its inputs go to the private Supabase Storage bucket
`vote-stance` under `2021/inputs/`. Three parquet files and a manifest are
staged in data/interim/vote_stance/inputs/ (gitignored: articles.parquet
holds licensed text). Every check is a hard assert and runs before anything
is uploaded. After the upload, the files are fetched back through
`remote_inputs.fetch_inputs` and checked against the manifest.

Nothing here prints article text.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from mediapos.config import DATA_INTERIM, REPO_ROOT
from mediapos.manifest import sha256_file
from mediapos.remote_inputs import client, ensure_private_bucket, fetch_inputs

BUCKET, PREFIX = "vote-stance", "2021/inputs"
DATA_FILES = ("articles.parquet", "votes.parquet", "checks.parquet")
STAGING = DATA_INTERIM / "vote_stance" / "inputs"
NER_ARTICLES = DATA_INTERIM / "ner" / "articles.parquet"  # ids and metadata, no text
PARQUET_DIR = REPO_ROOT / "data" / "corpus" / "parquet"
PULL_MANIFEST = REPO_ROOT / "data" / "out" / "continuous_pull_manifest.json"
OUTLETS = REPO_ROOT / "data" / "out" / "outlets.csv"
SWISSVOTES = REPO_ROOT / "data" / "raw" / "swissvotes" / "swissvotes_dataset.csv"

EXPECTED = {"articles": 3_024, "de": 2_074, "fr": 950, "votes": 13, "outlets": 15,
            "duplicated_ids": 71}  # fmt: skip
VOTE_IDS = [str(v) for v in range(638, 651)]
TYPES = {
    "initiative": "popular initiative",
    "mandatory_referendum": "mandatory referendum",
    "optional_referendum": "optional referendum",
}
PARTIES = ("sps", "gps", "svp")
ARTICLE_COLUMNS = ["article_id", "vote_id", "medium_code", "outlet", "language",
                   "local_date", "voting_day", "lag_days", "head", "subhead", "body"]  # fmt: skip


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


def outlet_names() -> dict[str, str]:
    """Swissdox code -> outlet name, spliced series merged (`A>B`)."""
    core = pd.read_csv(OUTLETS).query("role == 'core'")
    return {
        code: row.outlet for row in core.itertuples() for code in row.codes.split(">")
    }


def load_texts(meta: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str], int, int]:
    """Head, subhead, body from each article's own quarter file, sha256-checked.

    The first row in file order is kept for a duplicated id (the NER rule).
    Returns the texts, the checked digests, and the duplicated-id counts.
    """
    quarters = json.loads(PULL_MANIFEST.read_text())["quarters"]
    frames, checked, dup_ids, dup_differ = [], {}, 0, 0
    for quarter, group in meta.groupby("quarter"):
        path = PARQUET_DIR / f"{quarter}.parquet"
        digest = sha256_file(path)
        assert digest == quarters[quarter]["parquet_sha256"], (
            f"{quarter}: sha256 mismatch"
        )
        checked[quarter] = digest
        table = pq.read_table(path, columns=["id", "head", "subhead", "body"],
                              filters=[("id", "in", group["id"].tolist())]).to_pandas()  # fmt: skip
        dups = table[table["id"].duplicated(keep=False)].fillna("")
        dup_ids += dups["id"].nunique()
        dup_differ += int(
            (
                dups.groupby("id")[["head", "subhead", "body"]].nunique().max(axis=1)
                > 1
            ).sum()
        )
        frames.append(table.drop_duplicates("id", keep="first"))
    return pd.concat(frames, ignore_index=True), checked, dup_ids, dup_differ


def build() -> tuple[dict[str, pd.DataFrame], dict]:
    meta = pd.read_parquet(NER_ARTICLES)
    texts, checked, dup_ids, dup_differ = load_texts(meta)
    names = outlet_names()

    articles = meta.merge(texts, on="id", how="left", validate="one_to_one")
    articles = articles.rename(columns={"id": "article_id"})
    articles["outlet"] = articles["medium_code"].map(names)
    articles["local_date"] = pd.to_datetime(articles["local_date"]).dt.date
    articles["voting_day"] = pd.to_datetime(articles["voting_day"]).dt.date
    articles["lag_days"] = [
        (d - v).days
        for d, v in zip(articles["local_date"], articles["voting_day"], strict=True)
    ]
    for col in ("head", "subhead", "body"):
        articles[col] = articles[col].fillna("")
    articles = articles[ARTICLE_COLUMNS].sort_values(["vote_id", "article_id"])

    sb = client()
    votes = pd.DataFrame(
        sb.table("votes")
        .select("vote_id, date, type, title_de, title_fr")
        .in_("vote_id", VOTE_IDS)
        .execute()
        .data
    )
    sv = pd.read_csv(SWISSVOTES, sep=";", low_memory=False,
                     usecols=["anr", "titel_kurz_e", "mediaton-d", "mediaton-f"])  # fmt: skip
    anr = pd.to_numeric(sv["anr"], errors="coerce")
    sv = sv[anr.isin([float(v) for v in VOTE_IDS])].copy()
    sv["vote_id"] = pd.to_numeric(sv["anr"]).astype(int).astype(str)
    votes = votes.merge(
        sv[["vote_id", "titel_kurz_e"]], on="vote_id", validate="one_to_one"
    )
    votes = votes.rename(columns={"titel_kurz_e": "title_en"})
    votes["type"] = votes["type"].map(TYPES)
    votes = votes[["vote_id", "date", "type", "title_de", "title_fr", "title_en"]]
    votes = votes.sort_values("vote_id").reset_index(drop=True)

    recs = pd.DataFrame(
        sb.table("party_recommendations")
        .select("vote_id, actor_code, recommendation")
        .in_("vote_id", VOTE_IDS)
        .in_("actor_code", list(PARTIES))
        .execute()
        .data
    )
    checks = recs.pivot(index="vote_id", columns="actor_code", values="recommendation")
    checks = checks.rename(columns={p: f"rec_{p}" for p in PARTIES}).reset_index()
    tone = sv[["vote_id", "mediaton-d", "mediaton-f"]].rename(
        columns={"mediaton-d": "mediaton_d", "mediaton-f": "mediaton_f"}
    )
    checks = checks.merge(tone, on="vote_id", validate="one_to_one")
    for col in ("mediaton_d", "mediaton_f"):
        checks[col] = pd.to_numeric(checks[col], errors="raise")
    checks = checks[
        ["vote_id", *[f"rec_{p}" for p in PARTIES], "mediaton_d", "mediaton_f"]
    ]
    checks = checks.sort_values("vote_id").reset_index(drop=True)

    frames = {
        "articles.parquet": articles.reset_index(drop=True),
        "votes.parquet": votes,
        "checks.parquet": checks,
    }
    info = {"parquet_sha256_checked": checked, "duplicated_ids": dup_ids,
            "duplicated_ids_with_differing_text": dup_differ}  # fmt: skip
    return frames, info


def check(frames: dict[str, pd.DataFrame], info: dict) -> dict[str, dict]:
    """Run every check, print it, and fail on the first that does not hold."""
    articles, votes, checks = (frames[f] for f in DATA_FILES)
    results: dict[str, dict] = {}

    def record(name: str, passed: bool, detail: object) -> None:
        results[name] = {"passed": bool(passed), "detail": detail}
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}: {detail}")
        assert passed, f"check failed: {name}"

    langs = articles["language"].value_counts().to_dict()
    record("article_rows", len(articles) == EXPECTED["articles"], len(articles))
    record("languages", langs == {"de": EXPECTED["de"], "fr": EXPECTED["fr"]}, langs)
    record("unique_pairs", not articles[["article_id", "vote_id"]].duplicated().any(),
           "one row per (article, vote)")  # fmt: skip
    empty = int((articles["body"].str.strip() == "").sum())
    record("every_article_has_a_body", empty == 0, f"{empty} empty bodies")
    record("outlets", articles["outlet"].notna().all()
           and articles["outlet"].nunique() == EXPECTED["outlets"],
           f"{articles['outlet'].nunique()} outlets, {int(articles['outlet'].isna().sum())} unmapped")  # fmt: skip
    lags = (int(articles["lag_days"].min()), int(articles["lag_days"].max()))
    record("window_-56_to_+3", lags[0] >= -56 and lags[1] <= 3, f"lag days {lags}")
    record("votes", sorted(votes["vote_id"]) == VOTE_IDS
           and set(articles["vote_id"]) == set(VOTE_IDS), f"{len(votes)} votes")  # fmt: skip
    record("vote_fields", votes.notna().all().all(), "no missing title or type")
    record("checks_fields", len(checks) == EXPECTED["votes"] and checks.notna().all().all(),
           f"{len(checks)} rows, no missing value")  # fmt: skip
    record("duplicated_ids", info["duplicated_ids"] == EXPECTED["duplicated_ids"],
           f"{info['duplicated_ids']} ids twice in their quarter file, "
           f"{info['duplicated_ids_with_differing_text']} with differing text; first row kept")  # fmt: skip
    return results


def stage(frames: dict[str, pd.DataFrame], checks: dict, info: dict) -> dict:
    STAGING.mkdir(parents=True, exist_ok=True)
    files = {}
    for name, frame in frames.items():
        path = STAGING / name
        frame.to_parquet(path, index=False)
        files[name] = {"rows": len(frame), "sha256": sha256_file(path)}
    dirty = git("status", "--porcelain", "--", "src", "scripts")
    manifest = {
        "spec": "docs/vote_stance_spec.md",
        "bucket": BUCKET,
        "prefix": PREFIX,
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"),
        "git_dirty_code": dirty.splitlines(),
        "files": files,
        "checks": checks,
        "input": {
            "ner_articles": str(NER_ARTICLES.relative_to(REPO_ROOT)),
            "pull_manifest": str(PULL_MANIFEST.relative_to(REPO_ROOT)),
            **info,
        },  # fmt: skip
    }
    (STAGING / "manifest.json").write_text(
        json.dumps(manifest, indent=2, default=str) + "\n"
    )
    return manifest


def upload(manifest: dict) -> None:
    ensure_private_bucket(BUCKET)
    storage = client().storage.from_(BUCKET)
    for name in (*DATA_FILES, "manifest.json"):
        content_type = (
            "application/json" if name.endswith(".json") else "application/octet-stream"
        )
        storage.upload(f"{PREFIX}/{name}", (STAGING / name).read_bytes(),
                       file_options={"upsert": "true", "content-type": content_type})  # fmt: skip
        print(f"  uploaded {BUCKET}/{PREFIX}/{name}")
    print("Round trip:")
    with tempfile.TemporaryDirectory() as tmp:
        fetched = fetch_inputs(BUCKET, PREFIX, DATA_FILES, Path(tmp))
        assert fetched == manifest, "fetched manifest differs from the staged one"
        print(
            f"  [PASS] {len(DATA_FILES)} files and the manifest fetched back, sha256 and rows match"
        )


def main() -> None:
    frames, info = build()
    print("Checks:")
    checks = check(frames, info)
    manifest = stage(frames, checks, info)
    print(
        f"Staged in {STAGING.relative_to(REPO_ROOT)} at commit {manifest['git_commit'][:7]}"
    )
    if manifest["git_dirty_code"]:
        print(f"  WARNING: uncommitted code changes: {manifest['git_dirty_code']}")
    for name, meta in manifest["files"].items():
        print(f"  {name}: {meta['rows']:,} rows, sha256 {meta['sha256'][:16]}…")
    if "--dry-run" in sys.argv[1:]:
        print("Dry run: nothing uploaded.")
        return
    print("Upload:")
    upload(manifest)


if __name__ == "__main__":
    main()
