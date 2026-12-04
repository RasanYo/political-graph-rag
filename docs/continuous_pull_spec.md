# Spec — continuous Swissdox pull, 2017–2026, and its storage

**Status:** draft, 2026-12-04. **Board line:** "Pull every article of the
outlet set continuously, 2017-01 → 2026-11, and store it as Parquet and in
Supabase". **Branch:** `feat/continuous-pull`, cut from `develop`.

**Read first:** `docs/outlets.md` (which outlets and why) and
`.claude/skills/swissdox/SKILL.md` (the API, and the traps that cost a
round-trip). This spec does not repeat them.

## 1. Goal

One rerunnable, resumable pipeline that downloads **every article** published
by the outlet set between **2017-01-01 and 2026-12-02**, with no topic filter,
and turns it into:

1. Quarterly `.tsv.xz` archives as Swissdox delivers them (local cache).
2. Quarterly Parquet files with the content parsed to text (local, and in a
   private Supabase Storage bucket).
3. Two Supabase tables filled now: `corpus_pulls` and `outlet_month_counts`.
4. A versioned manifest and a versioned check report, whose numbers can be
   quoted in the report.
5. The per-outlet coverage verdict that finalises `docs/outlets.md`.

**Why continuous and unfiltered.** We want each outlet's article frequency
around a vote over any horizon, including coverage a year before or after the
vote day. A window fixed at download time would decide that horizon before
anything has been measured. A server-side keyword filter is case-sensitive,
whole-word and blind to captions, so it would lose articles in a way that
cannot be measured. Relevance is decided locally, later. Unfiltered pulls also
give the denominator: visibility is a share of attention.

**Why these bounds.** The study covers the votes of 2018–2026 (80 proposals on
28 voting days, from the `votes` table). Starting on 2017-01-01 leaves at least
14 months before the first of them (2018-03-04). The upper bound is a **fixed
constant**, `PULL_UNTIL = 2026-12-02`, not "today", for the same reason as
`VOTES_UNTIL` in the vote inventory: a rerun must reproduce the counts.

*Amended 2026-12-04, before any vote-filter result:* the bound was first
2026-11-30. The vote filter (`docs/vote_filter_spec.md`) takes articles up to
3 days after each voting day, and the last voting day of the study is
2026-11-29, so the bound moved to 2026-12-02. Only 2026Q4 was pulled again;
the superseded 2026Q4 receipt is kept in
`data/out/continuous_pull_superseded.json`. December 2026 is a partial month
and, like October and November, is left out of the coverage verdict. 2008–2017
is out of scope until the method works on this slice.

## 2. Out of scope

- The relevance filter, and the `articles` and `article_votes` tables. Their
  schema depends on the relevance method, whose verdict is still open
  (`docs/relevance_method_test_spec.md`, M3 not run). A later spec adds them.
- De-duplication across print and online codes and across Tamedia titles. This
  spec **measures** the overlap and reports it; it does not drop anything.
- Entity extraction, tone, positions.

## 3. Sources and codes

23 Swissdox codes, all in one query per quarter:

| Role | Codes |
|---|---|
| Core (15 outlets, 18 codes) | `NZZ` `TPS` `TA` `HEU` `TDG` `BLI` `TLM` `NNTLM` `ZWA` `ZWAO` `ZWAS` `ZWSO` `SRF` `RTS` `AZM` `BAZ` `WEW` `WOZ` |
| Reserves | `SBLI` `NZZS` `SGT` `TLMD` |
| Sanity check | `BU` |

Reserves and `BU` are pulled now, in the same queries, so that replacing a
failing outlet never needs a second pull made on a different date.

The list lives in **one constant** in code, read from `data/out/outlets.csv`
(the `codes` column, split on `>`), never retyped. Every code is checked
against `data/raw/swissdox/swissdox_sources.json` before any submit: an
unknown code passes validation silently and drops the outlet from the pull.
The source list's declared periods are **not** used for anything: on our own
pulls they are wrong in both directions (`HEU` declared "1997–2011", `RTS`
"2008–2019", `AZM` "2007", all three present in 2024).

## 4. The queries

- **One query per calendar quarter**, 2017Q1 → 2026Q4, the last one cut at
  `PULL_UNTIL`: 40 queries. Quarters do not overlap; both date bounds are
  inclusive.
- **No `content`, `doctypes` or `languages` filter.** An omitted filter means no
  filtering.
- **All 16 columns**, `maxResults: 1000000`. Both are mandatory; without them
  `/query` returns a bare HTTP 500.
- **Name** `mediapos-cont-<YYYY>Q<n>`; `comment` carries the git commit;
  `expirationDate` = submit date + 60 days.
- Built with `mediapos.queries.build_query`, extended with an argument for the
  code list. Its default behaviour must not change: `04_pull_all.py` uses it.

**Expected volume** (extrapolated from the 19 calibration windows, 2018–2024:
~1,035 articles/day for these 23 codes, ~1,170 B/article compressed): about
**3.75 M articles, ~4.4 GB of `.tsv.xz`**, ~94 k articles per quarter. This is
an estimate to size the disk, never a check: 2017 and 2025–2026 are not
measured, and `estimateResults` from `/status` is ignored.

## 5. What to build

- **`src/mediapos/pull.py`** — quarter list, code list, receipt read/write,
  measuring an archive (counts per code × month, per language, per doctype,
  min/max `pubtime`). Pure functions where possible.
- **`src/mediapos/corpus.py`** — `.tsv.xz` → Parquet, reusing
  `mediapos.preprocess.split_content` for the XML (body, captions, boxes,
  notes as separate columns). Does not change `preprocess.py` behaviour.
- **`scripts/17_pull_continuous.py`** — entry point, three modes:
  - `--validate`: build all 40 queries, check codes, submit each with
    `test="1"`, paced `PACE_SECONDS` (12 s) apart, retrying a 500 before
    believing it. Submits nothing for real. **Always run first.**
  - default: pull. For each quarter without a valid receipt: submit, poll
    `/status/<id>` (start 20 s, back off to 300 s), download in streaming to
    `data/corpus/continuous/<YYYY>Q<n>.tsv.xz`, measure, write the receipt.
    Read the id as `queryId` **or** `id`. Quarters are submitted one at a time,
    20 s apart.
  - `--resume` is implicit: a quarter whose archive exists and whose sha256
    matches its receipt is skipped, never resubmitted.
- **`scripts/18_corpus_to_parquet.py`** — archives → Parquet, upload to
  Storage, fill the two tables. `--dry-run` stops before any upload.
- **`supabase/migrations/20261204120000_corpus.sql`** — creates
  `corpus_pulls` and `outlet_month_counts`. Idempotent, RLS on with no policy,
  grants to `service_role` only, ending with `notify pgrst, 'reload schema'`,
  same pattern as `20261203120000_vote_inventory.sql`. Extend the smoke test of
  `scripts/07_apply_migrations.py` to the two tables.
- **Storage:** private bucket `corpus`, objects `parquet/<YYYY>Q<n>.parquet`
  and `manifest.json`.

Paths: archives under `data/corpus/continuous/`, Parquet under
`data/corpus/parquet/`, both gitignored (check `.gitignore` covers them before
the first download). Versioned under `data/out/`:
`continuous_pull_receipts.json`, `continuous_pull_manifest.json`,
`continuous_pull_checks.json`, `outlet_coverage.json`.

## 6. Data layout

**Parquet, one file per quarter, zstd.** One row per Swissdox row — nothing
dropped. Columns: the 15 metadata columns as delivered (`content` excluded),
`pubtime` parsed to a UTC timestamp, plus `body`, `captions`, `boxes`, `notes`
from `split_content`, and `parser_version`. The raw XML stays in the `.tsv.xz`,
which is kept: re-parsing never needs a new pull.

Note that `id` is **not unique** in Swissdox output (`preprocess.keep_longest`
exists for that reason). The Parquet keeps every version; the number of
repeated ids per quarter is reported.

**`corpus_pulls`** — one row per quarter: `quarter` (pk), `date_from`,
`date_to`, `query_id`, `query_yaml`, `codes` (text[]), `submitted_at`,
`finished_on`, `n_articles`, `archive_bytes`, `archive_sha256`,
`parquet_sha256`, `storage_path`, `git_commit`.

**`outlet_month_counts`** — one row per (code, month): `medium_code`,
`month` (date, first of month), `n_articles`, `n_chars` (sum of `char_count`),
`n_unique_ids`, `quarter` (fk → `corpus_pulls`). Primary key
(`medium_code`, `month`). This is the denominator of every share computed
later. Months with zero articles are **written as 0**, not left out: a missing
row and an empty month must not look the same.

## 7. Checks

Hard asserts, run before anything is uploaded, results written to
`continuous_pull_checks.json`:

1. **Codes:** all 23 in `swissdox_sources.json`.
2. **Completeness:** 40 receipts, quarters contiguous from 2017-01-01 to
   `PULL_UNTIL`, no gap, no overlap.
3. **Truncation:** no quarter with `n_articles == maxResults`. If one hits it,
   split that quarter into months and pull again.
4. **Integrity:** each archive's sha256 matches its receipt; each Parquet's row
   count equals its archive's row count; each Storage object, downloaded back,
   matches its sha256 in the manifest.
5. **Bounds:** every `pubtime` falls inside its quarter. Rows outside are
   counted and listed by code, not silently dropped.
6. **Reproducibility:** on the 805 days covered by the 19 calibration windows
   in `data/out/pull_receipts.json`, per-code article counts from the new pull
   are compared with the old ones. Not an assert: Swissdox may have added or
   corrected articles since September 2026. Every difference is reported by
   code and window, and a difference above 1 % on any code is flagged in the
   DEVLOG entry.

Reported, not asserted:

- the code × month matrix (it is `outlet_month_counts`);
- for each splice (`ZWA`→`ZWAO`, `ZWAS`→`ZWSO`, `TLM`→`NNTLM`): the months
  where both codes are present, and the share of articles of the print code
  whose `head` also appears in the online code the same week;
- repeated ids per quarter;
- the last three months against the median of the previous twelve, per code,
  to see Swissdox's ingestion lag.

## 8. Coverage verdict for the outlet set

This closes the board line "Check per-year Swissdox coverage of the 15
outlets". **The thresholds below are fixed in this spec, before the
continuous counts are read.** Full disclosure: per-code counts on the 19
calibration windows (2018–2024, 44 days each) were seen on 2026-12-04 while
sizing the pull. All 18 core codes had articles in every one of them. They say
nothing about 2017, 2025–2026, or the months between windows.

An outlet's **series** is its code, or, for a spliced outlet, the print code up
to the last month it has at least one article, then the online code (as in
`docs/outlets.md`). Months are counted from 2017-01 to 2026-09; October and
November 2026 are left out because of the ingestion lag.

**What the test is for.** It looks for **holes in the Swissdox archive**, not
for outlets that publish little. A newspaper does not stop publishing for a
month; when the archive shows nothing, or a collapse, for a month, the archive
is missing data (as `TPSO` and `SGTO` are before 2020). Normal variation —
summer, the end of the year, a quiet news month — moves a series by 20–40 %,
not by 75 %.

Let *M* be the series' median monthly count over the whole test period, and
*m(t)* its **local median**: the median over the 13 months centred on month
*t* (*t* − 6 … *t* + 6), cut at the ends of the test period (never fewer than
7 months). A month is **thin** if its count is below 0.25 × *m(t)*. The local
median is used so that a slow, real decline of an outlet is not read as a
hole, while an abrupt collapse still is. A hole of up to 3 months leaves at
least 10 untouched months in the window, so it cannot drag its own reference
down.

The outlet **passes** if all four hold:

1. ***M* ≥ 100 articles per month.** A guard against near-empty codes, stated
   for what it is: the floor was chosen knowing the weeklies' level on the
   calibration windows (WOZ ≈ 150, Weltwoche ≈ 300 a month), and is set below
   it so that they pass. It is not a claim about how many articles a position
   estimate needs; that question belongs to the vote-selection step.
2. **No month with zero articles.** The most direct sign of a hole.
3. **No run of 3 or more consecutive thin months.** Votes are about three
   months apart, so three thin months in a row can erase one vote's whole
   campaign for that outlet. One or two isolated thin months may be an
   ingestion glitch; they are tolerated and listed.
4. **At most 6 thin months in total** (about 5 % of the 117 months tested).
   Beyond that the outlet is chronically under-covered, even without a long
   run.

Two cases the test cannot tell apart from a hole, to be reported as such and
not explained away:

- **An abrupt, real drop in output.** `NNTLM` (Le Matin online) fell from
  ~3,500 to 826 articles in the late-2023 calibration window, about 24 % of its
  level. If that holds, it fails rule 3, and that is the right outcome for
  positioning it on those votes, but the report must say it is a drop in
  output, not an archive hole, if the evidence says so.
- **A level jump at a splice.** When a series switches from a print code to an
  online code, its volume can change with the format alone. Thin months right
  at a splice are listed separately, with both codes' counts.

A failing outlet is replaced by the first reserve of the same kind and
language that passes the same test, or dropped if there is none, as
`docs/outlets.md` says. The verdict is written to `outlet_coverage.json` and to
`docs/outlets.md`, whose status then moves from "pending" to "final".
`outlet_coverage.json` holds, per outlet: *M*, every thin month with its count
and *m(t)*, the longest thin run, the verdict, and the rule that failed.

*Thresholds confirmed with the user on 2026-12-04, before the pull: 100, a
13-month local median, 0.25, runs of 3, 6 in total. Once the pull has run,
they do not move.*

## 9. Order of work

1. Branch, board line `[.]`, this spec merged as the reference.
2. `pull.py` + `17_pull_continuous.py --validate`: 40 queries valid.
3. Real pull, all 40 quarters, receipts committed.
4. Checks 1–6 and the coverage verdict.
5. Migration applied, `18_corpus_to_parquet.py` run, Storage and tables filled,
   integrity re-checked.
6. PR to `develop`, DEVLOG entry, board line `[x]`.

## 10. Rules

- No article text in any committed file, log line, PR text or check report.
  Reports carry counts, codes, dates and hashes only.
- Credentials from `.env` only: `SWISSDOX_API_KEY`, `SWISSDOX_API_SECRET`,
  `SUPABASE_URL`, `SUPABASE_SECRET_KEY`.
- Every number in `continuous_pull_checks.json` and `outlet_coverage.json` is
  recomputed by rerunning the scripts from the archives; none is typed by hand.
