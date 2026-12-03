# Federal vote inventory — sources, fetch, storage

**Status:** sub-step 1 of 3 (scouting), 2026-12-03. Spec:
`docs/vote_inventory_scouting_spec.md`. No code, data or migration here.
Every link below was opened. Files were downloaded only to a scratch
directory outside the repo to read their columns. Nothing under `data/` was
used.

## 1. Sources

| # | Source · publisher | Covers | Format / access | Licence |
|---|---|---|---|---|
| A | [Real-time data on federal popular votes](https://opendata.swiss/en/dataset/echtzeitdaten-am-abstimmungstag-zu-eidgenoessischen-abstimmungsvorlagen) · Federal Statistical Office (BFS), on opendata.swiss. [Codebook](https://bfspoku.github.io/wd-poku/codebook_popvotes.html) | Calendar + results, **1981 →** today. One JSON per voting day. National, canton, district and commune levels. Titles in DE/FR/IT/RM/EN | JSON, one file per day. On voting Sunday the file is served from `ogd-static.voteinfo-app.ch`, later from the BFS DAM API | BFS open data; terms of use not shown on the page we fetched (see note) |
| B | [Swissvotes dataset](https://swissvotes.ch/page/dataset) · Année Politique Suisse, Univ. Bern. [Codebook (DE)](https://swissvotes.ch/page/dataset/codebook-de.pdf) | Calendar, national + cantonal results, **recommendations of 46 named parties and associations**, plus free-text lists of other actors. 1848 → announced votes | One CSV/XLSX, 719 rows × 874 columns, overwritten in place (file dated 30-11-2026) | CC BY 4.0, citation required |
| C | [Empfehlungen der Parteien … (T 17.03.01.04)](https://statistik.admin.ch/de/asset/37036722) · BFS. Up to 2010 the sheets also credit the Institute of Political Science, Univ. Bern | Recommendations of about 9–14 national parties, **parties only, no associations**, 1970–2026 | XLSX, one wide sheet per year, DE/FR | OPEN-BY (free use, cite the source) |
| D | [Detailed results (T 17.03.01.02)](https://statistik.admin.ch/de/asset/37065952) · BFS | National results, 1848–2026 | XLSX, one sheet per decade, with live formulas | OPEN-BY |
| E | [Past votes](https://www.admin.ch/en/popular-votes-chronology) / [vote pages](https://www.bk.admin.ch/de/volksabstimmung?date=2020-09-27) · Federal Chancellery (BK) | The legal record: date, vote number, validated result | HTML only, rendered by JavaScript. No bulk export | — |
| F | [Federal vote results (CSV)](https://opendata.swiss/en/dataset/eidgenossische-abstimmungsresultate) · BFS | National + cantonal results | CSV | — |

**Retained**

- **Calendar → A.** It is the official machine-readable record. It carries the
  vote number, date, DE/FR titles and type (`vorlagenArtId`: 1 mandatory
  referendum, 2 optional referendum, 3 popular initiative, 4 initiative with
  counter-proposal, 5 counter-proposal, 6 tie-break question). B is the
  cross-check.
- **Results → A.** Its validated figures equal the Federal Chancellery's to
  the vote, and it gives canton (and commune) results. D is rejected, see the
  spot-check below.
- **Recommendations → B, cross-checked against C.** C is the official table
  but a poor primary source. It has parties only, and each year sheet has its
  own layout and its own codes: numbers up to 2011, words from 2012. B covers
  parties *and* the main associations (economiesuisse, SGV, SBV, SGB,
  Travail.Suisse, …) with one documented coding. **The caveat: B lists the BFS
  among its sources for recommendations**, alongside the press, Année Politique
  and party websites. So B and C are not independent, and their agreement
  shows consistent coding, not separate confirmation.

**Swissvotes recommendation codes** (`p-<actor>`, codebook p. 21–22):
`1` yes · `2` no · `3` actor decided not to recommend · `4` blank ballot ·
`5` free vote · `8` prefer counter-proposal (tie-break) · `9` prefer
initiative (tie-break) · `66` neutral (1848–1969 only) · `9999` organisation
did not exist · `.` unknown.

**Note on licences:** the opendata.swiss page for A did not render its terms
of use in what we fetched, and the opendata.swiss CKAN API answered 403 from
this sandbox. Sub-step 2 reads the licence from the API and records it in the
manifest.

### Spot-check: 27 September 2020 (vote 631, Begrenzungsinitiative)

| | BK (E) | BFS JSON (A) | Swissvotes (B) | BFS XLSX (D) |
|---|---|---|---|---|
| Yes votes | 1,233,995 | 1,233,995 | 1,233,995 | **1,233,809** |
| No votes | 1,988,349 | 1,988,349 | 1,988,349 | **1,988,120** |
| Yes share | 38.29 % | 38.29 % | 38.29 % | 38.29 % |
| Turnout | 59.49 % | 59.49 % | 59.49 % | **59.47 %** |
| Cantons yes : no | 3 ½ : 17 5/2 | 3+1 half : 17+5 halves | 3.5 : 19.5 | 3 ½ : 17 5/2 |
| Outcome | rejected | rejected | rejected | rejected |

A, B and E agree to the vote on all five proposals of that day (631–635). D
differs by a few hundred votes, which looks like un-updated provisional
counts. D also lists vote 689 twice and leaves out the tie-break questions.
**D is not used.**

Recommendations for 631: FDP no, CVP no, SP no, SVP **yes**, Greens no, GLP
no, BDP no, EVP no in both B and C. B also gives EDU yes, PdA no,
economiesuisse no, SGB no, SGV no. In C the PdA and EDU cells are empty for
that date.

**Whole-period agreement, B vs C, 2000–2026, with C's codes translated into
B's: 2,688 of 2,799 cells agree (96 %).** For the core parties (FDP,
CVP/Mitte, SP, SVP, Greens, GLP, BDP), all 11 disagreements are coding
artefacts, not different recommendations:

- C has blank cells for the BDP before it was founded (B: `9999`).
- In 2010, C codes the tie-break question 552.3 as `1`/`2` for
  initiative/counter-proposal (its footnote 4). B codes it `9`/`8`.

The remaining 100 disagreements concern small parties (Lega, PdA, LPS, CSP,
SD, EDU): one source has a code where the other has a blank, `-`, `*` or
`•`. Three are real conflicts:

- 577 (2013), PdA: C no, B free vote.
- 569 (2013), CSP: C free vote, B no recommendation.
- 543 (2009), PdA: C unknown, B no recommendation.

## 2. How we fetch it

**Shared identifier.** The Federal Chancellery's vote number links every
source. Swissvotes stores it as `anr` (`631`, `552.1`). The BFS JSON uses
`vorlagenId = anr × 10` (`6310`, `5521`), and so does table C from 2021
(`6380`). Before 2021, C uses `anr` itself. We store the BK form (`631`,
`552.1`) as text.

**Endpoints**

- A: `https://ogd-static.voteinfo-app.ch/v1/ogd/sd-t-17-02-YYYYMMDD-eidgAbstimmung.json`.
  This worked for 20000312, 20101128, 20200927, 20260308 and 20261129, 4–6 MB
  each. The canonical list of files and their DAM URLs is the CKAN record
  `https://ckan.opendata.swiss/api/3/action/package_show?id=echtzeitdaten-am-abstimmungstag-zu-eidgenoessischen-abstimmungsvorlagen`.
  The dataset with the commune structure as on each voting day is the sibling
  package `echtzeitdaten-zu-den-eidgenossischen-abstimmungen-gemeindestand-am-datum-der-abstimmung`.
- B: `https://swissvotes.ch/page/dataset/swissvotes_dataset.csv`.
- C (cross-check only): `https://dam-api.bfs.admin.ch/hub/api/dam/assets/37036722/master`.
  The asset id changes with every new version.

**What sub-step 2's script does**

1. **Download** B and C. Get the list of voting days from CKAN, falling back
   to the distinct dates in B, then download one A file per day since
   2000-01-01. Keep each raw file with its URL, timestamp and sha256.
2. **Verify** with hard asserts:
   - Expected size, as of the B file dated 2026-11-30: **243 proposals on 85
     voting days, 2000-03-12 → 2026-11-29**, of which 4 are tie-break
     questions (465.3, 489.3, 552.3, 682.3).
   - A and B have the same set of vote numbers.
   - National yes/no counts are equal between A and B for every vote, and any
     difference is listed.
   - Every recommendation cell in B is a known code.
   - Agreement between B and C is reported per party.
3. **Normalise** into the long tables of § 3.
4. **Upload** the raw files and a manifest to a private bucket, then the
   tables, and download the files back to check their sha256.

**Pitfalls found**

- **B is overwritten in place** at a fixed URL with no version number. It
  also contains announced votes with no result yet: five rows dated
  2027-02-28. Filter on date, and treat the manifest hash as the version.
- **B's file format:** UTF-8 with BOM, `;` separator, CRLF line endings, 874
  columns. `anr` is parsed as a float (`631.0`), so read it as a string. The
  `.` missing-value marker sits inside numeric columns.
- **Renamed and merged parties in B.** `p-cvp` stops and `p-mitte` starts in
  2021, after the CVP and BDP merged into Die Mitte, and `p-bdp` ends in 2020.
  The FDP and LPS merged in 2009 (`p-lps`). An actor that does not exist yet
  is coded `9999`, which is not "no recommendation".
- **A's last votes are provisional.** The 2026 files still have
  `provisorisch = true` until the Federal Council validates them, which takes
  2–6 months. Store the flag and refetch.
- **A's `hauptvorlagenId`** links counter-proposals to their initiative in
  the 2026 file but is null in the 2010 file. Rebuild the links from the vote
  number (`552.1/.2/.3`) instead.
- **Dates shown by our scrapers were off by one day**: 26 Sep 2020 instead of
  27, 28 Nov 2026 instead of 29. The scrapers render in a US time zone. Take
  the date from `abstimmtag` in A, never from a rendered page.
- **C changes format from sheet to sheet**: numeric codes up to 2011, words
  from 2012 (`Ja`, `Stimmfreigabe`, `Gegenentwurf`), and the empty-cell
  marker varies between blank, `-`, `*` and `•`. This is why C is a
  cross-check and not the primary source.

## 3. How we store it (Supabase)

One migration in `supabase/migrations/`, idempotent, with RLS on and grants to
`service_role` only, the same pattern as `20261202120000_tone_tables.sql`.

- **`votes`** — `vote_id text pk` (BK number, `631`, `552.1`), `bfs_id int`
  (`6310`), `date date`, `title_de`, `title_fr`, `type` (`mandatory_referendum`
  / `optional_referendum` / `initiative` / `counter_proposal` / `tie_break`),
  `parent_vote_id text null` (initiative ↔ counter-proposal ↔ tie-break),
  `double_majority bool`, `provisional bool`, `source_url`.
  *Changes from the spec:* `bfs_id` joins the A files, `parent_vote_id` is
  needed because a tie-break has no yes/no meaning, and `provisional` tracks
  validation.
- **`vote_results`** — `vote_id`, `level` (`national` / `canton`), `unit`
  (`CH` or canton code), `yes_votes`, `no_votes`, `yes_share`, `turnout`,
  `accepted bool`, and for the national row `cantons_yes`, `cantons_no` as
  decimals (3.5). Primary key `(vote_id, level, unit)`. Commune results stay in
  the raw JSON in the bucket: the study does not need them now.
- **`actors`** — `actor_code pk` (Swissvotes code: `svp`, `sps`, `eco`, …),
  `name_de`, `name_fr`, `kind` (`party` / `association` / `conference`),
  `wikidata_qid text null`, `successor_code null` (`cvp → mitte`,
  `bdp → mitte`, `lps → fdp`). *Change from the spec:* the QID belongs to the
  actor, not to each recommendation, so a separate table holds it once. Cross-
  lingual entity linking fills it later.
- **`party_recommendations`** — long format: `vote_id`, `actor_code`,
  `recommendation` (`yes` / `no` / `free` / `none` / `blank` /
  `prefer_counter` / `prefer_initiative` / `unknown`), `raw_code text` (as in
  the source), `source` (`swissvotes`). Primary key `(vote_id, actor_code)`.
  `9999` rows are dropped, since the actor did not exist. `none` (code 3, the
  actor decided not to recommend) and `unknown` (`.`) stay distinct. Swissvotes'
  free-text "other organisations" lists are not loaded.
- **Bucket `vote-inventory`** (private): the raw B CSV, the C XLSX, the A
  JSON files, and `manifest.json` with, per file, the source URL, download
  date, sha256, byte size, and row or vote counts, plus the git commit. The
  pattern is the one in `scripts/06_upload_tone_inputs.py`.

The recommendations validate latent axes and are never used to fit them
(`CLAUDE.md`). Their provenance is recorded per row (`source`, `raw_code`) so
that any use for calibration in the report can be stated.
