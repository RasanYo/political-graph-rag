# Spec — vote axes, article stance and the B / B\* indices, 2021 votes

**Status:** draft, 2026-12-10. **Measures:** `docs/vote_bias_measures.md`.
**Codebook:** `docs/vote_stance_codebook.md`. **Slice:** the 13 federal
proposals voted in 2021, German and French, the 15 outlets: the same 3,024
articles as the NER and depiction runs.

## 1. What we measure, and what we cannot claim

**The question.** For each outlet and each 2021 vote: did its coverage, read
article by article, push readers toward yes or toward no? Projected on the
vote's axes: did that push favour the left's position, and on which themes?

**Three steps:**
1. **Vote axes.** Three LLMs code each vote: left–right in {−1, 0, +1}, and
   five thematic axes in {−1, 0, +1, n/a}. The kept value is the majority.
   Stored in Supabase `votes`.
2. **Article stance.** The same three LLMs label each (article, vote) pair:
   pro, con, mixed, neutral, no_argument. The kept label is the majority.
3. **Indices.** B, left–right B\* and the thematic B\* per outlet × vote,
   computed by a script and shown by a notebook, vote by vote.

**What the run can show:**
- whether three models from three labs agree, on the axes and on the labels;
- differences between outlets in the push of their coverage, on the same vote;
- two external checks: the left–right coding against a rule on party
  recommendations, and the pooled B against the fög tonality in Swissvotes.

**What it cannot show.**
- Validity against human readers: no human labels in this run. Three agreeing
  models can share a bias.
- An outlet's voting recommendation, intent, or influence on readers or on
  other outlets. B describes the coverage. Titles and captions say "push of
  the coverage", never "the outlet supports".
- With 13 votes, period means are descriptive, not estimates of a stable
  outlet position.

**Out of scope:** attention, coverage share, visibility bias (they are in
`docs/vote_bias_measures.md`, later work); other years; the outlet–actor graph.

## 2. Inputs

**Articles.** The 3,024 (article, vote) pairs of `article_votes` (Supabase)
with a 2021 `voting_day`, as in `data/interim/ner/articles.parquet`: 2,074 de,
950 fr. Window: 56 days before to 3 days after the voting day, as drawn by
the vote filter (labels accepted, recall 0.849, never called validated).

| Voting day | Proposals (articles) |
|---|---|
| 2021-03-07 | 638 face covering (326), 639 e-ID (168), 640 Indonesia (122) |
| 2021-06-13 | 641 drinking water (117), 642 pesticides (92), 643 Covid-19 Act (173), 644 CO2 Act (495), 645 PMT (135) |
| 2021-09-26 | 646 99 % initiative (172), 647 marriage for all (345) |
| 2021-11-28 | 648 nursing (183), 649 justice (104), 650 Covid-19 Act 2nd revision (592) |

**Text.** `head`, `subhead` and `body` from the article's own quarter file
`data/corpus/parquet/<quarter>.parquet`, checked against
`data/out/continuous_pull_manifest.json` (sha256). Captions, boxes and notes
are left out, as in the NER run. Only the article's own quarter file is read.
In it, **71 of the 3,024 ids appear twice** (read 2026-12-10), always with the
same headline and publication time; in 60 of them the two bodies differ. The
rule is the NER run's: the first row in file order is kept, so the text is
the one the NER and depiction runs read. The count is recorded in the
manifest and stated as a limit (§ 10).

**Outlets.** `data/out/outlets.csv`, core rows. Spliced codes merge into one
outlet: `ZWA` + `ZWAO` = 20 Minuten, `ZWAS` + `ZWSO` = 20 minutes, `TLM` +
`NNTLM` = Le Matin. That gives 15 outlets, 9 de and 6 fr.

**Votes.** `votes` (Supabase): `vote_id`, `date`, `type`, `title_de`,
`title_fr`. The English short title is Swissvotes' `titel_kurz_e`
(`data/raw/swissvotes/swissvotes_dataset.csv`, joined on `anr`). None of the
13 is a counter-proposal or a tie-break.

**For the checks only, never sent to a model:**
- `party_recommendations` (Supabase) for `sps`, `gps`, `svp`;
- Swissvotes `mediaton-d` and `mediaton-f` (fög tonality, per language).

### 2.1 Remote inputs

The run executes in a Claude Code cloud session that has no `data/`. Its
inputs are staged once, locally (P0), to the private Supabase Storage bucket
`vote-stance` under `2021/inputs/`:

| File | Rows | Content |
|---|---|---|
| `articles.parquet` | 3,024 | `article_id, vote_id, medium_code, outlet, language, local_date, voting_day, lag_days, head, subhead, body` |
| `votes.parquet` | 13 | `vote_id, date, type, title_de, title_fr, title_en` |
| `checks.parquet` | 13 | `vote_id, rec_sps, rec_gps, rec_svp, mediaton_d, mediaton_f` |
| `manifest.json` | — | sha256 and row count per file, git commit, date |

`remote_inputs.py` is generalised (bucket, prefix and file list as
parameters; `fetch_tone_inputs` keeps its behaviour). The fetch refuses any
file whose sha256 or row count differs from the manifest.

## 3. Models and calls

### 3.1 Models

All three through the Swiss AI Research API (OpenAI-compatible,
`https://api.swissai.svc.cscs.ch/v1/chat/completions`, key
`SWISSAI_RESEARCH_API_KEY`). Chosen on 2026-12-10 from a five-vote probe:

| Slot | Model id | Lab |
|---|---|---|
| `gptoss` | `RCP-AIaaS/openai/gpt-oss-120b` | OpenAI |
| `glm` | `CSCS-Inference/zai-org/GLM-5.3` | Zhipu |
| `kimi` | `RCP-AIaaS/moonshotai/Kimi-K3.1-Pro` | Moonshot |
| stand-in | `RCP-AIaaS/deepseek-ai/DeepSeek-V4.1-Flash-1017` | DeepSeek |

**Why these.** Three labs, so errors are less likely to be shared. In the
probe all three returned valid JSON and agreed with the reference coding on
the left–right and main thematic axes. Rejected: Apertus 70B (no left–right
value on two clearly right-wing proposals), gemma 4 (broken JSON), Qwen3.5
397B (timeouts), DeepSeek (repeated 429 / 500 that day; it is the stand-in).

**The stand-in** replaces a model that does not answer at P0, or that fails
the health bar (§ 6). The swap is recorded in `data/out/vote_stance.json`
and in the DEVLOG.

### 3.2 Settings

- `temperature` 0; `max_tokens` 1,500 (vote axes) and 1,000 (articles);
  reasoning left at the server default, reasoning text never stored.
- Structured output with the JSON schema of § 3.4 through `response_format`.
  If a model's server refuses it (checked at P0), the call goes without it
  and the first JSON object in the answer is parsed. Recorded per model.
- Timeout 300 s per call. Retries on 429, 5xx, timeouts and network errors:
  up to 6, exponential backoff from 5 s. A call that still fails is not
  written, so a rerun retries it.
- Concurrency per model: starts at 4, set from the pilot's 429 rate, at most
  16. Recorded.
- Stored per call: `served_model` (the `model` field of the answer), input,
  output and reasoning tokens, latency. The API reports no cost: there is no
  dollar cap; tokens are reported.

### 3.3 Client

`entity_run.Model` gains an `endpoint` option (URL, key variable, no
OpenRouter provider routing, cost 0). Default behaviour is unchanged, and the
existing tests pass unchanged. Cache file, key per request and attempt,
truncated-line handling and resume are reused as they are.

### 3.4 Validation of a call

**Vote axes.** Valid when the JSON parses, the six keys are present,
`left_right` is in {−1, 0, 1}, and each thematic value is in
{−1, 0, 1, "n/a"}. Integers given as strings (`"1"`) are accepted. Anything
else: the call is invalid, its raw answer kept, `error` set.

**Article stance.** Valid when the JSON parses and `label` is one of the five.
- `evidence` must be non-empty unless the label is `no_argument`, and found
  verbatim in the text sent (after collapsing whitespace and ignoring U+00AD),
  as in the depiction run.
- A failed evidence check does **not** void the label: it sets
  `quote_ok = false` and is counted per model (health, § 6).

### 3.5 Keys

`key` = sha256 of (`unit ids`, `model id`, `replicate`, `codebook_sha`,
`prompt_sha`). Unit ids are `vote_id` for Part A, `article_id, vote_id` for
Part B.

## 4. From calls to values

### 4.1 Vote axes

Per vote and axis, over the three models' valid calls:
- a value given by at least 2 models is kept, status `agreed`
  (`unanimous` when 3);
- otherwise status `split`, value null.

For a thematic axis, a kept `n/a` is stored as null with status `agreed`. A
`split` axis is left out of averages like `n/a`, and counted separately.

### 4.2 Article stance

Per (article, vote), over the three models' valid calls (replicate 0):
- a label given by at least 2 models is kept: `unanimous` or `majority`;
- otherwise `split`: no label, left out of B, counted;
- fewer than 2 valid calls: `incomplete`, treated like `split`.

Label to value: pro +1, con −1, mixed 0, neutral 0, no_argument none.

### 4.3 Indices (outlet × vote)

Over the kept labels of the outlet's articles on the vote:
- `n_pro`, `n_con`, `n_mixed`, `n_neutral`, `n_noarg`, `n_split`;
- `n_counted` = pro + con + mixed + neutral;
- **B** = (pro − con) / (pro + con + 2 × (neutral + mixed)), null if
  `n_counted` = 0;
- **left–right B\*** = B × the vote's `left_right` value (0 counts: B\* = 0);
  null when `left_right` is `split`;
- **thematic B\*** = B × the vote's value, for each axis that is not `n/a`
  or `split` (0 counts).
- 90 % bootstrap interval of B: articles resampled within the cell, 2,000
  draws, seed 0. B\* intervals are the B interval times the axis value.
- `thin` = `n_counted` < 5 (provisional, § 9).

**Period (outlet over the 13 votes):**
- mean left–right B\* over votes where it is not null and the cell is not
  thin; `n_votes` alongside;
- mean B\* per axis, the same rule;
- B is never averaged across votes without its axis: the sign of B depends on
  the vote.

**Pooled B per vote and language** (for the fög check): the same formula over
all the language's articles on the vote.

## 5. Persistence

**Supabase,** one migration `supabase/migrations/20261210120000_vote_stance.sql`,
applied locally at P0 (the remote session never has the Postgres connection
string). No article text and no quote in any table.

- `votes`, new columns:
  - `lr`, `welfare`, `environment`, `eu_openness`, `migration`, `economy`:
    `smallint`, check in (−1, 0, 1), null for `n/a` or `split`;
  - `axes_status jsonb`: per axis `unanimous` / `majority` / `split`, and
    whether the kept value is `n/a`;
  - `axes_codebook_sha text`, `axes_models text[]`, `axes_coded_at
    timestamptz`.
- `vote_stance_models`: `slot` pk, `model_id`, `active` (counted in the
  majority), `note`. A stand-in swap sets the replaced slot inactive.
- `vote_axis_calls`: `key` pk, `vote_id`, `model`, `served_model`,
  `codebook_sha`, `prompt_sha`, the six raw values as text, `reasons jsonb`
  (the model's reasons about the vote, no article text), `error`, tokens,
  `latency_s`, `created_at`.
- `article_stance_calls`: `key` pk, `article_id`, `vote_id`, `model`,
  `served_model`, `replicate`, `codebook_sha`, `prompt_sha`, `label`,
  `quote_ok`, `error`, tokens, `latency_s`, `created_at`. No `evidence`, no
  `reason`.
- view `article_stance`: one row per (article, vote, replicate 0), the three
  labels, the kept label, its value and its status, by the rule of § 4.2. It
  is checked against the Python aggregation (identical on every row).
- RLS on, no policy, grants to `service_role` only, as in the earlier
  migrations.

The remote session writes by upsert with `SUPABASE_URL` and
`SUPABASE_SECRET_KEY`, and reads every table back.

**Raw calls** (with evidence and reasons, so with article text) are
appended locally to `data/interim/vote_stance/calls_<model>.jsonl` and copied
to the private bucket `vote-stance` under `2021/calls/` every 10 minutes and
at the end of each phase. On start-up the session downloads them first, so a
restarted sandbox resumes instead of calling again. They are never committed.

**Committed outputs** (no text, no quote), in `data/out/`:

| File | Content |
|---|---|
| `vote_axes.csv` | 13 rows: per model and kept values, statuses |
| `article_stance_labels.parquet` | 3,024 rows: ids, outlet, language, the three labels, kept label, status, `quote_ok` per model |
| `vote_stance_indices.parquet`, `.csv` | one row per outlet × vote, § 4.3 columns |
| `vote_stance_period.csv` | one row per outlet: period means and `n_votes` |
| `vote_stance.json` | manifest and checks: models, served models, shas, counts, errors, every § 6 number, git commit |

## 6. Checks, with bars set before the run

Phase `checks` writes them to `data/out/vote_stance.json`. Bootstraps use
seed 0.

| Check | Measure | Bar |
|---|---|---|
| **Article agreement (gate)** | Krippendorff's α, nominal, 3 models, on the four classes that matter for B (pro, con, neutral ∪ mixed, no_argument), **per language** | α ≥ 0.667 in de **and** fr to use B as a result; ≥ 0.80 reliable |
| Article agreement, detail | α nominal on the five labels; α ordinal on the value (no_argument missing); confusion matrix per model pair | reported |
| Consensus coverage | share `split` + `incomplete`, per language and outlet | above 15 % in a language: flagged in the notebook |
| Vote-axis agreement | per axis: unanimous / majority / split counts over the 13 votes | reported; a split `left_right` is listed by vote |
| **Left–right external check** | rule: +1 if SP and Greens recommend yes and SVP no, −1 for the reverse, else 0. Agreement of the kept `left_right` with the rule on the votes where the rule is non-zero (11 of 13, read 2026-12-10: 643 and 649 are 0) | ≥ 0.80, reported with n. The rule checks; it never sets a value |
| **fög check** | Spearman ρ between pooled B per vote and `mediaton-d` (de), `mediaton-f` (fr), n = 13 each, with an exact permutation p | reported, not a gate: fög's outlets and coding differ from ours |
| Stability | 150 pairs (stratified by language and vote, seed 0) called again as replicate 1, per model: share of identical labels | a model below 0.90 is flagged |
| Health | per model: invalid rate, `quote_ok = false` rate, label distribution, P0 structured-output support | invalid > 10 % → replaced by the stand-in; quote failures > 10 % flagged |

**If the gate fails** in a language: indices are still computed and shown,
the notebook and every figure of that language are marked **exploratory**,
and the DEVLOG records the negative result.

## 7. The notebook

`notebooks/06_vote_stance.ipynb`, built and executed by
`scripts/make_vote_stance_notebook.py`, reads only `data/out/` files. No
article text, quote or reason in any cell or output.

1. **Instrument.** The § 6 table with each bar and verdict; the gate decides
   the label (result / exploratory) shown in every later title.
2. **The 13 votes.** One table: date, title, result (accepted / rejected),
   kept axis values with their status, the party-rule value.
3. **Per vote** (13 sections, in date order):
   - header: title, date, result, axis values;
   - a dot plot of B per outlet (15 rows, grouped by language), with the 90 %
     interval; thin cells hollow, cells with no article "—";
   - a table per outlet: `n_counted`, the five counts, `n_split`, B,
     left–right B\*, and the thematic B\* of the axes that apply.
4. **Across votes.** A heatmap of left–right B\* (outlet × vote); the period
   table (means and `n_votes`); captions say "13 votes, descriptive".
5. **Hand check.** B for 3 cells recomputed by hand from
   `article_stance_labels.parquet` and asserted equal to the indices file.

## 8. Code layout

| Path | Role |
|---|---|
| `docs/vote_stance_codebook.md` | both system prompts and templates |
| `src/mediapos/vote_stance.py` | pure functions: prompts, schemas, validation, evidence check, majority rules, value mapping, B, B\*, bootstrap, period means, party rule |
| `src/mediapos/remote_inputs.py` | generalised fetch (§ 2.1) |
| `src/mediapos/entity_run.py` | `endpoint` option (§ 3.3) |
| `scripts/27_stage_vote_stance_inputs.py` | P0, local: build, check and upload the inputs |
| `scripts/28_vote_axes.py` | phases `probe`, `run`, `store` |
| `scripts/29_article_stance.py` | phases `inputs`, `fixtures`, `pilot`, `run`, `replicates`, `store`, `sync` |
| `scripts/30_vote_stance_indices.py` | phases `indices`, `checks` |
| `scripts/make_vote_stance_notebook.py` | § 7 |
| `tests/test_vote_stance.py` | validation, evidence check, majority (all tie cases), value mapping, B on worked examples (incl. all-no_argument, n_counted 0), B\* with 0 / n/a / split, key determinism, party rule |
| `tests/fixtures/vote_stance_cases.json` | 10 invented short articles (5 de, 5 fr), two per label, with the expected label |

`pytest -q` passes before every commit that touches `src/`. Long phases run
detached (`setsid nohup … > data/interim/vote_stance/logs/<phase>.log`); logs
hold counts, ETA and errors, never text.

## 9. Phases

| Phase | Where | Done when |
|---|---|---|
| P0 Inputs and tables | **local**, before the remote session | migration applied and read back; bucket `vote-stance` holds the inputs, fetched back and checked; spec, codebook and P0 script pushed |
| P1 Code and tests | remote | modules, scripts and tests written; `pytest -q` passes |
| P2 Probe | remote | 1 call per model on each endpoint; structured-output support recorded; stand-in used if a model fails |
| P3 Vote axes | remote | 13 × 3 calls, kept values in `votes`, `vote_axes.csv` written |
| P4 Fixtures | remote | each model gets ≥ 8 of the 10 invented cases right |
| P5 Pilot | remote | 60 pairs (30 de, 30 fr, stratified by outlet and vote, seed 0) × 3. Gate: invalid ≤ 10 %, evidence failures ≤ 10 %, per model. Concurrency set. Codebook frozen at 1.0 |
| P6 Full run | remote | 9,072 calls minus the pilot's, errors listed |
| P7 Replicates | remote | 150 × 3 calls |
| P8 Store | remote | all tables upserted and read back identical; the view equals the Python aggregation |
| P9 Indices and checks | remote | `data/out/` files written; § 6 numbers in `vote_stance.json` |
| P10 Notebook, DEVLOG, TODO, PR | remote | notebook executed; PR to `develop` opened, not merged |

**What the pilot can change.** Mechanics only: the schema, parsing,
`max_tokens`, concurrency. The label and axis definitions are not edited after
P3 starts. If a definition proves unusable, the session stops and reports
instead of editing it. The fixtures are invented by us: they test whether a
model follows the codebook, not whether it reads like a human.

**Remote session prerequisites:**
- environment variables `SWISSAI_RESEARCH_API_KEY`, `SUPABASE_URL`,
  `SUPABASE_SECRET_KEY`; never `SUPABASE_CONNECTION_STRING`;
- network access to `api.swissai.svc.cscs.ch` and `*.supabase.co`;
- the P0 commit pushed to GitHub.

## 10. Limits, stated in the report

- No human labels: validity is unmeasured; agreement is not accuracy.
- The models may know the 2021 votes, the parties' positions and the outlets.
  For the axes, this weakens the independence of the party-rule check.
- The thematic axes have no external check; their coding is a coding choice.
- 13 votes; many outlet × vote cells are thin, especially the weeklies (WOZ
  59, Weltwoche 51 articles over the year).
- The corpus inherits the vote filter's recall (0.849); syndicated Tamedia
  copies count once per outlet, not de-duplicated.
- 71 article ids have two rows in the corpus, 60 with different bodies; the
  first row is used, as in the NER run, and the other is never read.
- Language and region: each outlet has one language; comparisons across
  languages are shown, but a gap between a de and a fr outlet can be region.

## 11. Open points

- **`thin` threshold: 5 counted articles**, provisional. To be confirmed by
  the user before P9; it changes no call.
- The minimum number of votes per axis for a period mean: none set; `n_votes`
  is always shown next to the mean.
- The Udris tonality index stays optional and is not computed here.
