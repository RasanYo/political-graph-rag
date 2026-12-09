"""Fetch, check, normalise and upload the federal vote inventory, 2000-2026.

    .venv/bin/python scripts/14_vote_inventory.py [--dry-run] [--force]

Sources and pitfalls: docs/vote_inventory_sources.md. Spec:
docs/vote_inventory_fetch_spec.md.

1. Download B (Swissvotes CSV), C (BFS T 17.03.01.04) and CKAN's list of A's
   files, then one A file (BFS JSON) per voting day, into
   data/raw/vote_inventory/ (gitignored). If CKAN refuses, the voting days come
   from B and the manifest says so.
2. Run every check of spec section 4.2. Each is a hard assert: all of them run
   and print, the check report is written, and the script then stops on the
   first failure -- before anything is normalised or uploaded.
3. Normalise into votes / actors / vote_results / party_recommendations.
4. Gzip each raw file into data/interim/vote_inventory_upload/, upload it with
   manifest.json to the private bucket `vote-inventory`, upsert the four
   tables, then download every object and count every table back.

`--dry-run` stops after step 3. `--force` re-downloads every file. The
manifest and the check report are written to data/out/ in both modes. The
tables must exist (supabase/migrations/20261203120000_vote_inventory.sql,
applied with scripts/07_apply_migrations.py).
"""

from __future__ import annotations

import gzip
import json
import math
import subprocess
import sys
import tempfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from mediapos.config import DATA_INTERIM, DATA_OUT, REPO_ROOT
from mediapos.manifest import Manifest, sha256_file
from mediapos.sources import vote_inventory as vi

MANIFEST_OUT = DATA_OUT / "vote_inventory_manifest.json"
CHECKS_OUT = DATA_OUT / "vote_inventory_checks.json"
STAGING = DATA_INTERIM / "vote_inventory_upload"
BUCKET = "vote-inventory"
MANIFEST_OBJECT = "manifest.json"

# Spec section 4.2, as of the Swissvotes file dated 2026-11-30.
EXPECTED_PROPOSALS = 243
EXPECTED_DAYS = 85
EXPECTED_FIRST, EXPECTED_LAST = date(2000, 3, 12), date(2026, 11, 29)
EXPECTED_TIE_BREAKS = {"465.3", "489.3", "552.3", "682.3"}
SPOT_631 = {
    "yes_votes": 1_233_995,
    "no_votes": 1_988_349,
    "turnout": 59.49,
    "cantons_yes": 3.5,
    "cantons_no": 19.5,
    "accepted": False,
}
# Agreeing cells, cells, with the translation in vote_inventory.C_VALUES.
# Sub-step 1 reported 2,688 / 2,799 but left no code to replay it; this
# figure replaces it (decided in PR 7).
EXPECTED_BC = (2_700, 2_839)
# Non-provisional votes whose national counts differ between A and B, where B
# has a count. Pinned: any new difference fails. Results come from A only.
EXPECTED_COUNT_DIFFS = {
    "530": ((601_070, 1_282_107), (601_071, 1_282_108)),
    "531": ((938_742, 918_990), (938_744, 918_990)),
    "532": ((804_728, 1_415_244), (804_730, 1_415_249)),
    "533": ((538_926, 1_634_191), (538_928, 1_634_196)),
    "534": ((661_310, 1_505_697), (661_312, 1_505_702)),
    "541": ((1_283_893, 631_560), (1_283_894, 631_560)),
    "542": ((953_173, 947_492), (953_173, 947_493)),
    "562": ((466_862, 1_482_667), (466_993, 1_482_536)),
    "665": ((1_884_096, 1_350_525), (1_884_096, 1_350_325)),
}
# B leaves 1,035 recommendation cells empty (not '.', and not defined by the
# codebook). Pinned, stored as `unknown` with raw_code ''.
EXPECTED_EMPTY_CODES = 1_035

TABLE_ORDER = ("votes", "actors", "vote_results", "party_recommendations")
TABLE_KEYS = {
    "votes": "vote_id",
    "actors": "actor_code",
    "vote_results": "vote_id,level,unit",
    "party_recommendations": "vote_id,actor_code",
}


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, check=True, capture_output=True, text=True
    ).stdout.strip()


# ----------------------------------------------------------------- download ----


def download(manifest: Manifest, *, force: bool) -> dict[str, Any]:
    b_path = vi.download_b(manifest, force=force)
    c_path = vi.download_c(manifest, force=force)
    b = vi.b_in_window(vi.load_b(b_path))
    b_days = sorted(set(b["date"]))

    ckan_path = vi.download_ckan(manifest, force=force)
    ckan: dict[date, str] | None = None
    licences: dict[date, str] = {}
    if ckan_path is not None:
        urls, licences = vi.ckan_days(ckan_path)
        ckan = {d: u for d, u in urls.items() if vi.VOTES_FROM <= d <= vi.VOTES_UNTIL}
        days, path_used = sorted(ckan), "ckan"
    else:
        days, path_used = b_days, "swissvotes_dates (CKAN refused)"
    manifest.note("voting_days_from", path_used)
    manifest.note("a_licences", sorted(set(licences.values())))

    a_files = vi.download_a(days, manifest, licences=licences, force=force)
    return {
        "b_all": vi.load_b(b_path),
        "b": b,
        "b_days": b_days,
        "ckan_days": sorted(ckan) if ckan is not None else None,
        "c_path": c_path,
        "a_files": a_files,
    }


# ------------------------------------------------------------------- checks ----


class Checks:
    """Run every check, print it, keep going; `raise_if_failed` stops after."""

    def __init__(self) -> None:
        self.results: dict[str, dict] = {}

    def record(self, name: str, passed: bool, detail: Any) -> None:
        self.results[name] = {"passed": bool(passed), "detail": detail}
        shown = (
            detail
            if not isinstance(detail, dict | list)
            else json.dumps(detail, ensure_ascii=False, default=str)
        )
        if len(str(shown)) > 600:
            shown = f"{str(shown)[:600]}… (full list in the check report)"
        print(f"  [{'PASS' if passed else 'FAIL'}] {name}: {shown}")

    @property
    def failed(self) -> list[str]:
        return [n for n, r in self.results.items() if not r["passed"]]

    def raise_if_failed(self) -> None:
        assert not self.failed, f"checks failed: {self.failed}"


def check(raw: dict[str, Any], a_votes: pd.DataFrame, a_results: pd.DataFrame,
          c: pd.DataFrame) -> Checks:  # fmt: skip
    ck = Checks()
    b, b_all = raw["b"], raw["b_all"]

    # Voting days: CKAN and B must agree when CKAN answers.
    if raw["ckan_days"] is not None:
        only_ckan = sorted(set(raw["ckan_days"]) - set(raw["b_days"]))
        only_b = sorted(set(raw["b_days"]) - set(raw["ckan_days"]))
        ck.record("ckan_days_equal_b_days", not only_ckan and not only_b,
                  {"days": len(raw["ckan_days"]), "only_ckan": only_ckan,
                   "only_b": only_b})  # fmt: skip
    else:
        ck.record("ckan_days_equal_b_days", True, "CKAN refused; days taken from B")

    # Size, in both sources.
    for name, ids, days in (
        ("size_b", set(b["anr"]), set(b["date"])),
        ("size_a", set(a_votes["vote_id"]), set(a_votes["date"])),
    ):
        ties = {i for i in ids if i.endswith(".3")}
        detail = {
            "proposals": len(ids),
            "days": len(days),
            "first": min(days),
            "last": max(days),
            "tie_breaks": sorted(ties),
        }
        ok = (len(ids), len(days), min(days), max(days), ties) == (
            EXPECTED_PROPOSALS, EXPECTED_DAYS, EXPECTED_FIRST, EXPECTED_LAST,
            EXPECTED_TIE_BREAKS,
        )  # fmt: skip
        ck.record(name, ok, detail)
    a_ties = set(a_votes.loc[a_votes["a_type_id"] == 6, "vote_id"])
    ck.record("tie_breaks_are_a_type_6", a_ties == EXPECTED_TIE_BREAKS, sorted(a_ties))
    announced = b_all.loc[b_all["date"] > vi.VOTES_UNTIL, ["anr", "datum"]]
    ck.record("announced_votes_dropped", True,
              f"{len(announced)} rows after {vi.VOTES_UNTIL} dropped: "
              f"{sorted(set(announced['datum']))}")  # fmt: skip

    # A <-> B join: vote_id (B's anr) to bfs_id = round(anr x 10).
    join_bad = [
        (anr, bfs)
        for anr, bfs in zip(a_votes["vote_id"], a_votes["bfs_id"], strict=True)
        if round(float(anr) * 10) != bfs
    ]
    only_a = sorted(set(a_votes["vote_id"]) - set(b["anr"]))
    only_b = sorted(set(b["anr"]) - set(a_votes["vote_id"]))
    ck.record("a_b_same_vote_numbers", not (only_a or only_b or join_bad),
              {"only_a": only_a, "only_b": only_b, "bad_bfs_id": join_bad})  # fmt: skip

    # National counts, A vs B.
    nat = a_results[a_results["level"] == "national"].set_index("vote_id")
    bb = b.set_index("anr")
    diffs, b_blank, prov_diffs = {}, [], []
    for vote_id, prov in zip(a_votes["vote_id"], a_votes["provisional"], strict=True):
        if vote_id not in bb.index:
            continue
        a_yes, a_no = (
            int(nat.at[vote_id, "yes_votes"]),
            int(nat.at[vote_id, "no_votes"]),
        )
        b_yes, b_no = (_int_or_none(bb.at[vote_id, c]) for c in ("volkja", "volknein"))
        if (a_yes, a_no) == (b_yes, b_no):
            continue
        if prov:
            prov_diffs.append(
                {"vote_id": vote_id, "a": [a_yes, a_no], "b": [b_yes, b_no]}
            )
        elif b_yes is None or b_no is None:
            b_blank.append(vote_id)  # B's counts are blank from 2024-06-09 on
        else:
            diffs[vote_id] = ((a_yes, a_no), (b_yes, b_no))
    n_prov = int(a_votes["provisional"].sum())
    ck.record("national_counts_a_equal_b", diffs == EXPECTED_COUNT_DIFFS,
              {"differences_where_b_has_counts": diffs,
               "unexpected": sorted(set(diffs) ^ set(EXPECTED_COUNT_DIFFS)),
               "b_blank_listed_not_asserted": b_blank, "provisional_votes": n_prov,
               "provisional_differences_listed_not_asserted": prov_diffs})  # fmt: skip

    # Spot-check 631.
    r = nat.loc["631"]
    got = {
        "yes_votes": int(r["yes_votes"]),
        "no_votes": int(r["no_votes"]),
        "turnout": round(float(r["turnout"]), 2),
        "cantons_yes": float(r["cantons_yes"]),
        "cantons_no": float(r["cantons_no"]),
        "accepted": bool(r["accepted"]),
    }
    ck.record("spot_check_631", got == SPOT_631, got)

    # Cantons: 26 per vote, summing to the national counts.
    cant = a_results[a_results["level"] == "canton"]
    per_vote = cant.groupby("vote_id")["unit"].nunique()
    short = per_vote[per_vote != 26].to_dict()
    missing = sorted(set(a_votes["vote_id"]) - set(per_vote.index))
    sums = cant.groupby("vote_id")[["yes_votes", "no_votes"]].sum()
    joined = sums.join(nat[["yes_votes", "no_votes"]], rsuffix="_ch")
    mism = joined[
        (joined["yes_votes"] != joined["yes_votes_ch"])
        | (joined["no_votes"] != joined["no_votes_ch"])
    ]
    ck.record("cantons_26_and_sum_to_national",
              not short and not missing and mism.empty,
              {"votes": len(per_vote), "not_26": short, "missing": missing,
               "sum_mismatch": mism.reset_index().to_dict("records")})  # fmt: skip

    # Recommendation codes in B.
    cells = b[vi.ACTOR_COLUMNS].melt(var_name="col", value_name="code")
    counts = cells["code"].value_counts().to_dict()
    unknown = {k: v for k, v in counts.items() if k not in vi.KNOWN_CODES}
    detail: dict[str, Any] = {"cells": len(cells), "code_counts": counts,
                              "not_a_known_code": unknown}  # fmt: skip
    if unknown:
        bad = b.melt(id_vars=["anr", "datum"], value_vars=vi.ACTOR_COLUMNS,
                     var_name="col", value_name="code")  # fmt: skip
        bad = bad[~bad["code"].isin(vi.KNOWN_CODES)]
        detail["by_actor"] = bad.groupby("col").size().to_dict()
        detail["by_date"] = bad.groupby("datum").size().to_dict()
        detail["proposals_affected"] = bad["anr"].nunique()
    ck.record("recommendation_codes_known",
              unknown == {"": EXPECTED_EMPTY_CODES}, detail)  # fmt: skip
    ck.record("no_code_66_after_2000", "66" not in counts, counts.get("66", 0))

    # B <-> C agreement.
    b_long = b.melt(id_vars="anr", value_vars=vi.ACTOR_COLUMNS, var_name="col",
                    value_name="b_code")  # fmt: skip
    b_long["actor_code"] = b_long["col"].str.removeprefix("p-")
    m = c.merge(b_long.rename(columns={"anr": "vote_id"}),
                on=["vote_id", "actor_code"], how="left", validate="1:1")  # fmt: skip
    assert m["b_code"].notna().all(), m[m["b_code"].isna()]
    m["agree"] = m["c_code"] == m["b_code"]
    per_party = (
        m.groupby("actor_code")["agree"].agg(agree="sum", cells="count").astype(int)
    )
    total = (int(m["agree"].sum()), len(m))
    dis = m[~m["agree"]].assign(c_raw=lambda d: d["c_raw"].map(_jsonable))
    ck.record("b_c_agreement",
              total == EXPECTED_BC,
              {"agree": total[0], "cells": total[1], "expected": list(EXPECTED_BC),
               "per_party": per_party.to_dict("index"),
               "disagreements": dis[["vote_id", "actor_code", "c_raw", "c_code",
                                     "b_code"]].to_dict("records")})  # fmt: skip
    return ck


def _int_or_none(raw: str) -> int | None:
    return int(raw) if raw.strip() not in ("", ".") else None


def _jsonable(v: Any) -> Any:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, date):
        return v.isoformat()
    if hasattr(v, "item"):
        return v.item()
    return v


# ---------------------------------------------------------- stage / upload ----


def records(df: pd.DataFrame) -> list[dict]:
    return [{k: _jsonable(v) for k, v in r.items()} for r in df.to_dict("records")]


def stage(manifest: Manifest) -> list[dict]:
    """Gzip each raw file (mtime 0: same bytes, same hash) into STAGING."""
    STAGING.mkdir(parents=True, exist_ok=True)
    objects = []
    for entry in manifest.entries:
        src = REPO_ROOT / entry["local_path"]
        name = f"raw/{src.relative_to(vi.RAW_DIR)}.gz"
        dest = STAGING / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as gz:
            gz.write(src.read_bytes())
        entry["object"] = name
        entry["sha256_gzip"] = sha256_file(dest)
        entry["bytes_gzip"] = dest.stat().st_size
        objects.append({"object": name, "path": dest, "sha256": entry["sha256_gzip"]})
    return objects


def upload(tables: dict[str, pd.DataFrame], objects: list[dict]) -> dict:
    from mediapos.remote_inputs import client

    sb = client()
    existing = {bk.id: bk for bk in sb.storage.list_buckets()}
    if BUCKET not in existing:
        sb.storage.create_bucket(BUCKET, options={"public": False})
    elif existing[BUCKET].public:
        sb.storage.update_bucket(BUCKET, options={"public": False})
    assert sb.storage.get_bucket(BUCKET).public is False, f"{BUCKET} is not private"
    storage = sb.storage.from_(BUCKET)
    every = [*objects, {"object": MANIFEST_OBJECT, "path": STAGING / MANIFEST_OBJECT,
                        "sha256": sha256_file(STAGING / MANIFEST_OBJECT)}]  # fmt: skip
    for obj in every:
        ctype = (
            "application/json"
            if obj["object"].endswith(".json")
            else "application/gzip"
        )
        storage.upload(
            obj["object"],
            obj["path"].read_bytes(),
            file_options={"upsert": "true", "content-type": ctype},
        )
    print(f"  uploaded {len(every)} objects to {BUCKET}")

    for name in TABLE_ORDER:
        rows = records(tables[name])
        for i in range(0, len(rows), 500):
            sb.table(name).upsert(
                rows[i : i + 500], on_conflict=TABLE_KEYS[name]
            ).execute()
        print(f"  upserted {len(rows):,} rows into {name}")

    print("Read back:")
    back: dict[str, Any] = {"objects": {}, "tables": {}}
    with tempfile.TemporaryDirectory() as tmp:
        for obj in every:
            path = Path(tmp) / "x"
            path.write_bytes(storage.download(obj["object"]))
            ok = sha256_file(path) == obj["sha256"]
            back["objects"][obj["object"]] = ok
            assert ok, f"round trip mismatch for {obj['object']}"
    print(f"  [PASS] {len(every)} objects, sha256 identical after the round trip")
    for name in TABLE_ORDER:
        n = sb.table(name).select("*", count="exact", head=True).execute().count
        back["tables"][name] = {"remote": n, "staged": len(tables[name])}
        print(f"  [{'PASS' if n == len(tables[name]) else 'FAIL'}] {name}: "
              f"{n:,} remote, {len(tables[name]):,} staged")  # fmt: skip
        assert n == len(tables[name]), f"row count mismatch in {name}"
    return back


# --------------------------------------------------------------------- main ----


def write_reports(manifest: Manifest, ck: Checks, extra: dict[str, Any]) -> None:
    commit = git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain", "--untracked-files=no", "--", "src", "scripts")
    for key, value in (
        ("votes_from", vi.VOTES_FROM.isoformat()),
        ("votes_until", vi.VOTES_UNTIL.isoformat()),
        ("git_commit", commit),
        ("git_dirty_code", dirty.splitlines()),
        ("bucket", BUCKET),
        *extra.items(),
    ):
        manifest.note(key, value)
    manifest.write()
    payload = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": commit,
        "votes_until": vi.VOTES_UNTIL.isoformat(),
        "failed": ck.failed,
        "checks": ck.results,
    }
    CHECKS_OUT.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=_jsonable) + "\n"
    )
    print(f"Wrote {MANIFEST_OUT.relative_to(REPO_ROOT)} and "
          f"{CHECKS_OUT.relative_to(REPO_ROOT)}")  # fmt: skip


def main() -> None:
    args = sys.argv[1:]
    dry_run, force = "--dry-run" in args, "--force" in args
    manifest = Manifest(MANIFEST_OUT)

    print("Download:")
    raw = download(manifest, force=force)
    print(f"  {len(manifest.entries)} files, voting days from "
          f"{manifest.notes['voting_days_from']}")  # fmt: skip
    a_votes, a_results = vi.parse_a(raw["a_files"])
    c = vi.parse_c(raw["c_path"])

    print("Checks:")
    ck = check(raw, a_votes, a_results, c)
    if ck.failed:
        write_reports(manifest, ck, {"stopped": "checks failed, nothing normalised"})
        ck.raise_if_failed()

    print("Normalise:")
    tables = {
        "votes": vi.votes_table(a_votes),
        "actors": vi.actors_table(),
        "vote_results": vi.results_table(a_results),
        "party_recommendations": vi.recommendations_table(raw["b"]),
    }
    counts = {name: len(df) for name, df in tables.items()}
    for name, n in counts.items():
        print(f"  {name}: {n:,} rows")
    objects = stage(manifest)
    print(f"Staged {len(objects)} gzipped files in {STAGING.relative_to(REPO_ROOT)}")

    if dry_run:
        write_reports(manifest, ck, {"table_rows": counts, "uploaded": False})
        (STAGING / MANIFEST_OBJECT).write_bytes(MANIFEST_OUT.read_bytes())
        print("Dry run: nothing uploaded.")
        return

    write_reports(manifest, ck, {"table_rows": counts, "uploaded": True})
    (STAGING / MANIFEST_OBJECT).write_bytes(MANIFEST_OUT.read_bytes())
    print("Upload:")
    back = upload(tables, objects)
    manifest.note("read_back", back)
    manifest.write()


if __name__ == "__main__":
    main()
