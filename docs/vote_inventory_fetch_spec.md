# Spec — fetching and storing the federal vote inventory

**Status:** draft, 2026-12-03. **Board line:** "Inventory all federal votes
since 2000 from Swissvotes, with party recommendations as ground truth".
**This is sub-step 2 of 3** on branch `feat/vote-inventory`:

| Sub-step | Branch (cut from `feat/vote-inventory`) | Output |
|---|---|---|
| 1. Scout sources, design storage | `feat/vote-inventory-scouting` | `docs/vote_inventory_sources.md` (merged) |
| 2. Fetch and store | `feat/vote-inventory-fetch` | script + migration + Supabase tables + manifest (this spec) |
| 3. Visualise | `feat/vote-inventory-viz` | a view of the inventory |

**Read `docs/vote_inventory_sources.md` first.** It is the source of every
decision below: which source serves what, the codes, the expected counts and
the pitfalls. This spec does not repeat its reasoning, only what to build.

## 1. Goal

One rerunnable script that takes every federal popular vote from
**2000-01-01 to 2026-11-30**, with its results and the actors'
recommendations, and turns it into:

1. Four Supabase tables: `votes`, `vote_results`, `actors` and
   `party_recommendations`.
2. The raw files in a private bucket.
3. A versioned manifest, and a versioned check report whose numbers can be
   quoted in the report.

The upper bound is a **fixed constant**, `VOTES_UNTIL = 2026-11-30`, not
"today". The inventory has to be reproducible: a vote held after the cutoff
must not change any count.

## 2. Sources (as retained in sub-step 1)

| Role | Source | URL |
|---|---|---|
| Calendar + results (A) | BFS OGD JSON, one file per voting day | `https://ogd-static.voteinfo-app.ch/v1/ogd/sd-t-17-02-{YYYYMMDD}-eidgAbstimmung.json` |
| List of A's files | opendata.swiss CKAN | `https://ckan.opendata.swiss/api/3/action/package_show?id=echtzeitdaten-am-abstimmungstag-zu-eidgenoessischen-abstimmungsvorlagen` |
| Recommendations (B) | Swissvotes CSV | `https://swissvotes.ch/page/dataset/swissvotes_dataset.csv` |
| Recommendations cross-check (C) | BFS table T 17.03.01.04 | `https://dam-api.bfs.admin.ch/hub/api/dam/assets/37036722/master` |

- **CKAN may refuse the request.** It returned 403 from a cloud sandbox in
  sub-step 1. If it does, take the voting days from the distinct dates in B
  within the window, and write in the manifest which path was used. If CKAN
  answers, the two date sets must be equal: hard assert.
- **C's asset id changes with each new BFS version.** Keep the id in one
  constant and record the downloaded version's "last change" footer in the
  manifest.
- **Do not take canton results from B.** `src/mediapos/sources/swissvotes.py`
  documents that B's per-canton columns are empty for vote days from
  2024-06-09 in at least one release. Canton results come from A only.

## 3. What to build

- **`src/mediapos/sources/vote_inventory.py`** — download, parse, verify and
  normalise, as pure functions that return DataFrames.
  - Reuse `mediapos.manifest.fetch` and `Manifest` for downloads and
    provenance.
  - Do not change the behaviour of `sources/swissvotes.py`: other code depends
    on it. Its parsing helpers may be imported if they fit.
- **`scripts/14_vote_inventory.py`** — the entry point.
  - `--dry-run` stops after staging and checking, with nothing uploaded.
  - `--force` re-downloads.
  - Same shape as `scripts/06_upload_tone_inputs.py`: the docstring says how
    to run it, and every check is a hard assert run before anything is
    uploaded.
- **`supabase/migrations/20261203120000_vote_inventory.sql`** — idempotent,
  RLS on, no policy, grants to `service_role` only, ending with
  `notify pgrst, 'reload schema'`. Same pattern as
  `20261202120000_tone_tables.sql`. `scripts/07_apply_migrations.py` already
  applies every file in order. Extend its smoke test to check that the four
  new tables exist.
- **Raw files** go under `data/raw/vote_inventory/` (gitignored).
- **Versioned outputs** go under `data/out/`:
  - `vote_inventory_manifest.json`
  - `vote_inventory_checks.json`

## 4. Pipeline

1. **Download.**
   - Get B and C.
   - Get the list of voting days: CKAN, or B as the fallback.
   - Get one A file per voting day in the window.
   - Record each file in the manifest with its URL, UTC download time,
     sha256, byte size and source role (A/B/C).
2. **Verify.** Hard asserts only; any failure stops the script before upload.
   - **Size:** **243 proposals on 85 voting days, 2000-03-12 → 2026-11-29**,
     of which 4 are tie-break questions: 465.3, 489.3, 552.3, 682.3.
   - **A ↔ B join:** both sources have the same set of vote numbers. The join
     is `vote_id` (B's `anr` as text, e.g. `631`, `552.1`) to
     `bfs_id = round(anr × 10)` (A's `vorlagenId`).
   - **Counts:** national yes and no counts are equal between A and B for
     every vote that is **not provisional** in A and has counts in B, except
     the 9 differences pinned in the script (530–534, 541, 542, 562, 665);
     any other difference fails. B's counts are blank from 2024-06-09 on:
     listed, not asserted. Differences on provisional votes are listed, not
     asserted. *(Amended after the first run, PR 7.)*
   - **Spot-check, vote 631:** 1,233,995 yes, 1,988,349 no, turnout 59.49 %,
     cantons 3.5 : 19.5, rejected.
   - **Canton results:** every vote has all 26 cantons in A, and their
     yes/no counts sum to the national counts.
   - **Recommendation codes:** every cell in B's 46 `p-*` actor columns is in
     {1, 2, 3, 4, 5, 8, 9, 9999, `.`}, except exactly **1,035 empty cells**,
     which the codebook does not define; they are stored as `unknown` with
     `raw_code` ''. Code `66` must not appear after 2000. *(Amended, PR 7.)*
   - **B ↔ C agreement**, with C's codes translated into B's:
     - Report it per party and overall.
     - It must give **2,700 of 2,839 cells**, with the translation documented
       in `vote_inventory.C_VALUES`. Sub-step 1 reported 2,688 of 2,799 but
       left no code to replay it. *(Amended, PR 7.)*
     - List every disagreement in the check report.
3. **Normalise** into the four tables of § 5:
   - Drop B rows dated after `VOTES_UNTIL`, which are announced votes.
   - Map A's `vorlagenArtId` to the type names.
   - Rebuild `parent_vote_id` from the vote number (`552.1/.2/.3`), not from
     A's `hauptvorlagenId`, which is null in older files.
   - Cantons yes/no as decimals: whole cantons + half cantons ÷ 2.
   - Take dates from A's `abstimmtag`.
4. **Stage and upload.**
   - Gzip each raw file into a staging directory and upload it to the private
     bucket `vote-inventory`, together with `manifest.json`. The manifest
     records the sha256 of both the original and the gzipped bytes.
   - Upsert the tables in order: `votes` → `actors` → `vote_results` →
     `party_recommendations`.
   - Then read back: download every object and compare its hash, and compare
     the row counts per table with the staged DataFrames.
5. **Write** the manifest and `vote_inventory_checks.json`, including the git
   commit and `VOTES_UNTIL`.

## 5. Schema

As in `docs/vote_inventory_sources.md` § 3, with these details fixed.

### `votes`

| Column | Type | Notes |
|---|---|---|
| `vote_id` | text pk | `631`, `552.1` |
| `bfs_id` | int unique | `6310`, `5521` |
| `date` | date | |
| `title_de` | text | |
| `title_fr` | text | |
| `type` | text, check in (`mandatory_referendum`, `optional_referendum`, `initiative`, `counter_proposal`, `tie_break`) | A's types 3 and 4 both map to `initiative` |
| `parent_vote_id` | text null, references `votes` | |
| `double_majority` | bool | |
| `provisional` | bool | |
| `source_url` | text | |

### `vote_results`

| Column | Type |
|---|---|
| `vote_id` | text, references `votes` |
| `level` | text, check in (`national`, `canton`) |
| `unit` | text: `CH`, or the canton's two-letter lower-case code (`zh`, `vd`, …) |
| `eligible` | int |
| `ballots` | int |
| `yes_votes` | int |
| `no_votes` | int |
| `yes_share` | numeric |
| `turnout` | numeric |
| `accepted` | bool |
| `cantons_yes` | numeric, national row only |
| `cantons_no` | numeric, national row only |

- Primary key `(vote_id, level, unit)`.
- **Canton codes:** map A's canton numbers 1–26 with a constant table checked
  against A's `geoLevelname`.
- **Tie-break rows:** `yes_share` means the share for the initiative, as in A.
  Add a column comment saying so.

### `actors`

| Column | Type |
|---|---|
| `actor_code` | text pk (B's suffix: `svp`, `sps`, `mitte`, `eco`, …) |
| `name_de` | text |
| `name_fr` | text |
| `kind` | text, check in (`party`, `association`, `conference`) |
| `wikidata_qid` | text null |
| `successor_code` | text null, references `actors` |

- **Names** come from B's codebook, pp. 21–22, written as a constant with the
  page reference.
- **Successor links:** `cvp → mitte`, `bdp → mitte`, `lps → fdp`.
- **Leave `wikidata_qid` null.** Entity linking fills it later. Do not guess
  QIDs here.

### `party_recommendations`

| Column | Type |
|---|---|
| `vote_id` | text, references `votes` |
| `actor_code` | text, references `actors` |
| `recommendation` | text, check in (`yes`, `no`, `none`, `blank`, `free`, `prefer_counter`, `prefer_initiative`, `unknown`) |
| `raw_code` | text |
| `source` | text, default `swissvotes` |

- Primary key `(vote_id, actor_code)`.
- **Code mapping:** 1 yes · 2 no · 3 none · 4 blank · 5 free ·
  8 prefer_counter · 9 prefer_initiative · `.` unknown.
- **Code 9999 produces no row**: the actor did not exist.
- **B's free-text "other organisations" columns are not loaded.**

Any schema change from this list is justified in the PR.

## 5b. Running it, and who holds the keys

- **Migrations** need `SUPABASE_CONNECTION_STRING`. Any session that has it
  applies them with `scripts/07_apply_migrations.py`, which creates the tables
  and turns RLS on.
- **The upload** needs `SUPABASE_URL` and `SUPABASE_SECRET_KEY`. If the
  session has them, run the full script. Otherwise run `--dry-run`, paste its
  check output into the PR, and say plainly that the upload is still to do.

## 6. Done when

- `scripts/14_vote_inventory.py --dry-run` runs end to end from an empty
  `data/raw/vote_inventory/`, and every assert of § 4.2 passes. Its printed
  check output goes in the PR.
- The migration exists and is idempotent.
- The full run has uploaded at least once, or the PR says who must run it and
  how.
- `data/out/vote_inventory_manifest.json` and
  `data/out/vote_inventory_checks.json` are committed. No raw file is
  committed.
- `ruff check` and `ruff format --check` pass on the new files.
- Committed on `feat/vote-inventory-fetch`, PR into `feat/vote-inventory`.

## 7. Out of scope

- Choosing the study window or the votes per year (next board line).
- Filling Wikidata QIDs.
- Person-level actors: MPs and Federal Councillors get their own table later,
  with dated party links.
- Parliamentary roll-calls.
- Any visualisation (sub-step 3).
