"""Weekly keyword-hit counts per outlet around every voting day, no text kept.

    .venv/bin/python -u scripts/25_vote_coverage_profile.py

Exploratory profile for the TODO task "who covers what, when". For each of the
voting days that have a frozen keyword list (data/out/vote_keywords.csv) and
each of the 15 core outlets, it counts, per week relative to the vote:

- `n_any`:  articles whose head, subhead or body matches a proposal's keywords;
- `n_head`: articles whose head or subhead matches them (a stricter signal);
- `n_total`: every article of the outlet that week (the attention baseline).

Week w covers the days J+7w .. J+7w+6, where J is the voting Sunday: week 0
is the voting day and the six days after it, week -1 the last campaign week.
The window runs from week -20 to week +5.

Keyword hits measure recall, not aboutness: a hit may be a passing mention,
and far from the vote the keywords of a recurring topic (AHV, CO2) also catch
unrelated coverage. The vote filter (scripts/20) decides aboutness, but only
within J-56 .. J+3 and for 2020-2024; this profile is wider and coarser.

Writes data/out/vote_coverage_profile.parquet (counts only) and
data/out/vote_coverage_profile.json (inputs, hashes, window, proposals).
No article text is printed, logged or written.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

from mediapos import vote_filter as vf
from mediapos.config import DATA_OUT, DATA_RAW, REPO_ROOT
from mediapos.manifest import sha256_file

SWISSVOTES = DATA_RAW / "swissvotes" / "swissvotes_dataset.csv"
KEYWORDS = DATA_OUT / "vote_keywords.csv"
OUTLETS = DATA_OUT / "outlets.csv"
CORPUS_MANIFEST = DATA_OUT / "continuous_pull_manifest.json"
PARQUET_DIR = REPO_ROOT / "data" / "corpus" / "parquet"
OUT_PARQUET = DATA_OUT / "vote_coverage_profile.parquet"
OUT_JSON = DATA_OUT / "vote_coverage_profile.json"

WEEK_FROM, WEEK_TO = -20, 5  # inclusive
ALL = "all"  # pseudo-proposal: an article matching any proposal of the day
WORKERS = 4  # one quarter with its text is ~1.5 GB in memory


def core_outlets() -> dict[str, tuple[str, str]]:
    """Swissdox code -> (outlet name, language); spliced codes map to one name."""
    o = pd.read_csv(OUTLETS, dtype=str)
    o = o[o["role"] == "core"]
    return {
        code: (r.outlet, r.language)
        for r in o.itertuples()
        for code in r.codes.split(">")
    }


def window(day: date) -> tuple[date, date]:
    return day + timedelta(days=7 * WEEK_FROM), day + timedelta(days=7 * WEEK_TO + 6)


def _scan_quarter(args: tuple) -> list[dict[str, Any]]:
    """Counts for one quarter file. `days`: (day_iso, {anr: pattern})."""
    path, codes, days = args
    cols = ["id", "pubtime", "medium_code", "head", "subhead", "body"]
    t = pq.read_table(path, columns=cols, filters=[("medium_code", "in", codes)])
    df = t.to_pandas().drop_duplicates("id", keep="first")
    local = pd.to_datetime(df["pubtime"], utc=True).dt.tz_convert("Europe/Zurich")
    df["local_date"] = local.dt.date
    head = (df["head"].fillna("") + "\n" + df["subhead"].fillna("")).map(vf.normalise)
    full = (head + "\n" + df["body"].fillna("").map(vf.normalise)).tolist()
    head = head.tolist()
    df = df[["medium_code", "local_date"]].reset_index(drop=True)

    out: list[dict[str, Any]] = []
    for day_iso, pats in days:
        day = date.fromisoformat(day_iso)
        f, to = window(day)
        idx = df.index[(df["local_date"] >= f) & (df["local_date"] <= to)]
        if len(idx) == 0:
            continue
        sub = df.loc[idx].copy()
        sub["week"] = [(d - day).days // 7 for d in sub["local_date"]]
        for (code, week), n in sub.groupby(["medium_code", "week"]).size().items():
            out.append(
                {"voting_day": day_iso, "anr": None, "code": code, "week": week,
                 "kind": "total", "n": int(n)}
            )  # fmt: skip
        union = re.compile("|".join(f"(?:{p})" for p in pats.values()))
        cand = [i for i in idx if union.search(full[i])]
        if not cand:
            continue
        rxs = {anr: re.compile(p) for anr, p in pats.items()}
        rows = []
        for i in cand:
            anrs_any = [a for a, rx in rxs.items() if rx.search(full[i])]
            anrs_head = [a for a, rx in rxs.items() if rx.search(head[i])]
            for kind, anrs in (("any", anrs_any), ("head", anrs_head)):
                for a in anrs + ([ALL] if anrs else []):
                    rows.append((sub.at[i, "medium_code"], sub.at[i, "week"], kind, a))
        hits = pd.DataFrame(rows, columns=["code", "week", "kind", "anr"])
        for (code, week, kind, anr), n in (
            hits.groupby(["code", "week", "kind", "anr"]).size().items()
        ):
            out.append(
                {"voting_day": day_iso, "anr": anr, "code": code, "week": week,
                 "kind": kind, "n": int(n)}
            )  # fmt: skip
    return out


def main() -> int:
    t0 = time.monotonic()
    manifest = json.loads(CORPUS_MANIFEST.read_text())
    pull_until = date.fromisoformat(manifest["pull_until"])
    outlets = core_outlets()
    codes = sorted(outlets)

    kw = pd.read_csv(KEYWORDS, dtype=str)
    kw["anr"] = kw["anr"].str.replace(r"\.0$", "", regex=True)
    kw_days = sorted(kw["voting_day"].unique())
    all_days = vf.voting_days(SWISSVOTES, kw_days[0], kw_days[-1])
    days = [d for d in all_days if d.day.isoformat() in set(kw_days)]
    missing = set(kw_days) - {d.day.isoformat() for d in days}
    if missing:
        raise SystemExit(f"keyword days absent from Swissvotes: {sorted(missing)}")

    patterns: dict[str, dict[str, str]] = {}
    proposals = []
    for d in days:
        k = kw[kw["voting_day"] == d.day.isoformat()]
        patterns[d.day.isoformat()] = {}
        for p in d.proposals:
            words = k.loc[k["anr"] == p.anr, "keyword"].tolist()
            if not words:
                raise SystemExit(f"{d.day} proposal {p.anr} has no keywords")
            patterns[d.day.isoformat()][p.anr] = vf.keyword_pattern(words).pattern
            proposals.append(
                {"voting_day": d.day.isoformat(), "anr": p.anr,
                 "title_de": p.title_short["de"], "title_fr": p.title_short["fr"]}
            )  # fmt: skip

    tasks, checked = [], {}
    for label, q in sorted(manifest["quarters"].items()):
        qf, qt = date.fromisoformat(q["date_from"]), date.fromisoformat(q["date_to"])
        wins = [
            (d.day.isoformat(), patterns[d.day.isoformat()])
            for d in days
            if not (window(d.day)[1] < qf or window(d.day)[0] > qt)
        ]
        if not wins:
            continue
        path = PARQUET_DIR / f"{label}.parquet"
        if sha256_file(path) != q["parquet_sha256"]:
            raise SystemExit(f"{label}: parquet sha256 differs from the pull manifest")
        checked[label] = q["parquet_sha256"][:16]
        tasks.append((str(path), codes, wins))
    print(f"{len(days)} voting days, {len(proposals)} proposals, "
          f"{len(tasks)} quarter files checked", flush=True)  # fmt: skip

    rows: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=WORKERS) as ex:
        for label, part in zip(checked, ex.map(_scan_quarter, tasks), strict=True):
            rows += part
            print(f"  {label}: {len(part)} count rows", flush=True)
    raw = pd.DataFrame(rows)
    raw["outlet"] = raw["code"].map(lambda c: outlets[c][0])
    raw = (
        raw.groupby(["voting_day", "anr", "outlet", "week", "kind"], dropna=False)["n"]
        .sum()
        .reset_index()
    )  # a spliced outlet's two codes add up

    # Dense grid: every (proposal or "all") x outlet x week, zeros made explicit.
    names = sorted({v[0] for v in outlets.values()})
    lang = {v[0]: v[1] for v in outlets.values()}
    keys = [(p["voting_day"], p["anr"]) for p in proposals]
    keys += [(d.day.isoformat(), ALL) for d in days]
    grid = pd.DataFrame(
        [(vd, a, o, w) for vd, a in keys for o in names
         for w in range(WEEK_FROM, WEEK_TO + 1)],
        columns=["voting_day", "anr", "outlet", "week"],
    )  # fmt: skip
    hits = raw[raw["kind"] != "total"].pivot_table(
        index=["voting_day", "anr", "outlet", "week"], columns="kind", values="n",
        aggfunc="sum", fill_value=0,
    ).reset_index()  # fmt: skip
    total = raw[raw["kind"] == "total"][["voting_day", "outlet", "week", "n"]]
    total = total.rename(columns={"n": "n_total"})
    prof = grid.merge(hits, how="left", on=["voting_day", "anr", "outlet", "week"])
    prof = prof.merge(total, how="left", on=["voting_day", "outlet", "week"])
    prof = prof.rename(columns={"any": "n_any", "head": "n_head"})
    for c in ("n_any", "n_head", "n_total"):
        prof[c] = prof[c].fillna(0).astype("int64")
    prof["language"] = prof["outlet"].map(lang)
    week_end = pd.to_datetime(prof["voting_day"]) + pd.to_timedelta(
        7 * prof["week"] + 6, unit="D"
    )
    prof["week_complete"] = week_end.dt.date <= pull_until
    prof = (
        prof[
            [
                "voting_day",
                "anr",
                "outlet",
                "language",
                "week",
                "n_any",
                "n_head",
                "n_total",
                "week_complete",
            ]
        ]
        .sort_values(["voting_day", "anr", "outlet", "week"])
        .reset_index(drop=True)
    )

    # ---- checks: each one a claim about the table, shown with its numbers ----
    checks: dict[str, Any] = {}
    checks["head_le_any"] = bool((prof["n_head"] <= prof["n_any"]).all())
    checks["any_le_total"] = bool((prof["n_any"] <= prof["n_total"]).all())
    per = prof[prof["anr"] != ALL].groupby(["voting_day", "outlet", "week"])["n_any"]
    al = prof[prof["anr"] == ALL].set_index(["voting_day", "outlet", "week"])["n_any"]
    mx, sm = per.max().reindex(al.index), per.sum().reindex(al.index)
    checks["all_between_max_and_sum"] = bool(((al >= mx) & (al <= sm)).all())
    tot = prof[prof["anr"] == ALL]
    zero = tot[(tot["n_total"] == 0) & tot["week_complete"]]
    checks["outlet_weeks_without_any_article"] = {
        f"{r.outlet} {r.voting_day} w{r.week}": 0 for r in zero.itertuples()
    }
    if not (checks["head_le_any"] and checks["any_le_total"]
            and checks["all_between_max_and_sum"]):  # fmt: skip
        raise SystemExit(f"a check failed: {checks}")

    prof.to_parquet(OUT_PARQUET, index=False)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, cwd=REPO_ROOT
    ).stdout.strip()
    meta = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": commit,
        "script": "scripts/25_vote_coverage_profile.py",
        "inputs": {
            "corpus_manifest": str(CORPUS_MANIFEST.relative_to(REPO_ROOT)),
            "corpus_manifest_sha256": sha256_file(CORPUS_MANIFEST),
            "parquet_checked": checked,
            "keywords_sha256": sha256_file(KEYWORDS),
            "outlets_sha256": sha256_file(OUTLETS),
            "swissvotes_sha256": sha256_file(SWISSVOTES),
        },
        "window_weeks": [WEEK_FROM, WEEK_TO],
        "week_definition": "week w = days J+7w .. J+7w+6, J the voting Sunday, "
        "local date of pubtime (Europe/Zurich)",
        "match": "vote_filter.keyword_pattern on normalised text; n_any on "
        "head+subhead+body, n_head on head+subhead",
        "pull_until": manifest["pull_until"],
        "outlet_codes": {o: [c for c in codes if outlets[c][0] == o] for o in names},
        "voting_days": [d.day.isoformat() for d in days],
        "proposals": proposals,
        "rows": int(len(prof)),
        "output_sha256": sha256_file(OUT_PARQUET),
        "checks": checks,
        "seconds": round(time.monotonic() - t0, 1),
    }
    OUT_JSON.write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({k: meta[k] for k in ("rows", "checks", "seconds")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
