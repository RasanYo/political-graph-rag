# Spec — how each outlet depicts each actor, scored by three LLMs

**Status:** draft, 2026-12-02. **Slice:** vote A-631 (Begrenzungsinitiative),
German articles only. **Replaces** two board lines: the ±1-sentence window
prototype and the NewsMTSC fine-tuning. Both score a window, and the measure
below needs the whole article.

## 1. What we measure, and what we cannot claim

**The construct.** For an (article, entity) pair: after reading the whole
article, in what light does it present the entity to a reader, independently
of the reader's own views? The full definition is `docs/tone_codebook.md`.

**Why the window approach is dropped.** The mDeBERTa NLI run on ±1 sentence
(`src/mediapos/tone.py`, Nov. 2026) scored Christoph Blocher at −0.71 in an NZZ
interview. The model read his negative stance on the EU as a negative
depiction of him. A window cannot separate the speaker from the target, and a
512-token encoder cannot read a whole article.

**What this run can show.**
- **Reliability:** do three models from three labs agree (Krippendorff's α)?
- **Robustness to the name:** does a label change when the entity's name is
  masked?
- **Differences between outlets** in how they depict the same camps.

**What it cannot show.** **Validity against human readers.** There are no
human annotators. Three agreeing models may share a bias. The report says this
plainly. A gap between outlets is a difference in depiction, never evidence of
intent, influence or contagion.

**Out of scope:** French, the other 18 windows, the outlet–actor graph,
latent positions.

## 2. Inputs

Uploaded once by `scripts/06_upload_tone_inputs.py` (branch
`feat/tone-llm-inputs`) to the private Supabase bucket `tone-inputs`, under
`a631_de/`:

| File | Rows | Content |
|---|---|---|
| `articles.parquet` | 343 | `id, medium_code, medium_name, pubtime, head, subhead, text` (cleaned text, spans index into it) |
| `mentions.parquet` | 9,139 | `id, start, end, mention, actor, entity, qid, status, resolved_from, filled` |
| `entities.parquet` | 621 | `entity, label, description, qid, mentions, articles, kind` (`person` / `organization`) |
| `manifest.json` | — | sha256 and row count for each file, check results, git commit |

The scorer gets them through `mediapos.remote_inputs.fetch_tone_inputs(dest)`.
That function downloads the files, checks every hash against the manifest and
re-checks `text[start:end] == mention` for all mentions. Any mismatch stops the
run before its first call.

**Camps** (for the visualisation only, never for scoring):
`data/review/a631_camps.csv`, versioned, one row per entity, with columns
`entity, camp, source`.
- Parties and associations get their camp from the recommendation columns
  `p-*` in `data/raw/swissvotes/swissvotes_dataset.csv`, row `anr = 631`:
  `1` = yes camp, `2` = no camp, `3` = free vote. Check the codes against
  `codebook-de.pdf`. For example: SVP, SD and EDU yes; FDP, SP, Greens, CVP,
  EVP, economiesuisse, the SGB union federation and the employers' union no;
  the farmers' union free.
- Persons get their party's camp through Wikidata P102 (member of political
  party), at the vote date.
- Everything else (the Federal Council, the EU, Operation Libero…) is coded by
  hand with `source = manual`, and the count of manual rows is reported.
- Camps come from outside the scores. They are never derived from the tone
  itself: that would be circular.

## 3. Scoring

### 3.1 Unit and volume
- One **pair** = (article, entity) present in `mentions.parquet`: 3,077
  pairs.
- For each pair: 2 conditions (`unmasked`, `masked`) × 3 models = **6 calls**,
  so 18,462 calls.
- Plus **replicates**: 50 stratified pairs, all 6 calls again with
  `replicate = 1`, which measures run-to-run variance.
- Rough budget: about 2,500 input tokens per call, so around $10 in total.
  The limit will be rate limits, not money.

### 3.2 Models (OpenRouter)

| Slot | Model id (dated snapshot) | `temperature` |
|---|---|---|
| `haiku` | `anthropic/claude-haiku-5.5-20261007` | not supported, omitted |
| `mistral` | `mistralai/mistral-small-2603` | 0 |
| `qwen` | `qwen/qwen3.8-flash-20260826` | 0 |

- **Reasoning off** through OpenRouter's `reasoning` parameter. The pilot
  checks that no reasoning tokens are billed.
- `max_tokens` = 400.
- Structured output with a JSON schema matching the codebook's output block.
- Provider routing: `{"data_collection": "deny"}`.
- `served_model`, `provider` and token counts are stored from every response.

### 3.3 Prompt
- **System:** `docs/tone_codebook.md` from `## The question` to the end,
  verbatim. `codebook_sha` = sha256 of exactly that text.
- **User:** a fixed template, with `prompt_sha` = sha256 of the template:
  ```
  Target: {target}
  Type: {kind}
  {spellings_line}

  Article:
  {text}
  ```
  - `unmasked`: `target` = the entity's most frequent spelling in this article,
    and `spellings_line` = `Also referred to as: …` listing every other
    spelling in this article (omitted if there are none).
  - `masked`: `target` = `Person A` or `Organisation A`, with no
    `spellings_line`.
  - `text` = the article's cleaned `text`, which already starts with the
    headline.
- Prompts are kept byte for byte: they are part of the cache keys, as with the
  Haiku NER.

### 3.4 Masking
- Every span of the target entity in this article, taken from
  `mentions.parquet`, is replaced by `Person A` (`kind = person`) or
  `Organisation A` (`kind = organization`). Spans are replaced from last to
  first so earlier offsets stay valid. Overlapping spans are merged first.
- **Only the target is masked.** The other entities stay named, because who
  criticises the target is part of the depiction.
- `leak_count` = occurrences, after masking, of the target's surname (for a
  person) or of any of its spellings of three or more characters, matched on
  word boundaries in the masked text. It catches descriptions such as "der
  SVP-Doyen" that our mentions do not cover. Masking therefore measures a
  **lower bound** of the name effect.

### 3.5 Validating each call
A call is **valid** when all of these hold:
1. the response parses as JSON matching the schema
2. `label` is in {−2, −1, 0, 1, 2, "n/a"}
3. every cue is in the codebook's closed list
4. if `label ≠ "n/a"`: at least one quote is found verbatim in the text that
   was sent (the masked text for `masked`), after collapsing whitespace

An invalid call keeps its `raw` response, gets `label = null`, and gives its
reason in `error`.

### 3.6 Aggregation per pair and condition
Computed in the view `tone_pairs` (§ 4), never stored by hand:
- `n_valid` = number of valid, non-`n/a` labels (0–3)
- `is_na` = at least 2 of the 3 models answered `"n/a"`
- `median` and `mean` over the valid non-`n/a` labels, **null if
  `n_valid < 2`**
- `delta_median` = unmasked `median` − masked `median`

The **median is the main score**: with three votes it ignores one model going
off on its own. The mean is kept alongside.

### 3.7 Execution
- **Concurrency:** the 3 models are called in parallel, with a separate
  semaphore per model (starting at 8, tuned in the pilot).
- **Retries:** HTTP 429/5xx, timeouts and unparsable JSON get 3 attempts with
  exponential backoff and jitter. After the last attempt the row is written
  with `error` set, never dropped.
- **Resume:** at start-up, read every `key` already in `tone_calls` for this
  `codebook_sha` and `prompt_sha`, and schedule only the missing ones.
  Rerunning the same command after a crash is always safe.
- **Key:** sha256 of `article_id, entity, model, condition, replicate,
  codebook_sha, prompt_sha`.
- **Run bookkeeping:** one row in `tone_runs` per invocation, with status
  `running`, then `done` or `failed`, plus counts in a final log line.
- **Order:** the unmasked pass first, then masked, so a partial run is already
  usable for V1.

## 4. Persistence (Supabase)

The tables are created by the upload session. This spec adds one migration,
`supabase/migrations/<ts>_tone_calls_v2.sql`. The tables are empty at that
point, so the change is free.

**`tone_calls` changes:**
- add `cues jsonb`
- replace `quotes_valid boolean` with `n_quotes int` and `n_quotes_valid int`
- add `leak_count int` (null for `unmasked`) and `replicate smallint not null
  default 0`
- add `prompt_sha text not null`

**`tone_pairs`:** a view, one row per (article, entity, replicate), with
`article_id, entity, medium_code, pubtime`:

| | unmasked | masked |
|---|---|---|
| per model | `u_haiku`, `u_mistral`, `u_qwen` | `m_haiku`, `m_mistral`, `m_qwen` |
| aggregate | `u_median`, `u_mean`, `u_n_valid`, `u_is_na` | `m_median`, `m_mean`, `m_n_valid`, `m_is_na` |

plus `delta_median` and `m_leak_count`. This is the "8 scores per pair": 6 model
labels and 2 aggregates, each aggregate as a median and a mean.

**What stays local:** `scripts/09_fetch_tone_results.py` exports `tone_calls`
and `tone_pairs` to `data/interim/a631_tone_llm_calls.parquet` and
`a631_tone_llm_pairs.parquet` (gitignored). All analysis reads those files,
never Supabase directly, so it stays reproducible after the remote run.

## 5. Diagnostics, read before any outlet comparison

`scripts/10_tone_diagnostics.py` reads the local parquet files, writes
`data/interim/a631_tone_llm_diagnostics.json` and prints every number. Every
bootstrap uses `mediapos.config.SEED`.

| Check | Measure | Proposed bar (fixed before the run) |
|---|---|---|
| Agreement between models | Krippendorff's α, ordinal, 3 models, unmasked, non-`n/a` | α ≥ 0.667 to use the scores; α ≥ 0.80 reliable |
| Run-to-run stability | per-model agreement between `replicate` 0 and 1 | exact agreement reported; a model below the inter-model α is flagged |
| Name effect: size | share of pairs whose median changes when masked; distribution of `delta_median` | reported |
| Name effect: shape | regression `delta ~ masked + entity + outlet` (September design) | slope on masked with \|β\| < 0.10 and a 95 % CI containing 0 |
| Name effect by camp | mean `delta_median` per camp, with a bootstrap CI | a camp whose CI excludes the others' is named in the report |
| Instrument health | per model: invalid rate, `n/a` rate, valid-quote rate, chosen cues | a model with > 10 % invalid calls is excluded and reported |
| Leakage | share of masked rows with `leak_count > 0`; the name-effect checks recomputed without them | reported |

**If the agreement bar or the name-effect slope bar fails:**
- tone does not weight the graph;
- the visualisations are still produced, marked exploratory;
- a DEVLOG entry records the negative result, as in September.

## 6. Visualisation

### 6.1 Figures
**Instrument panel:**
- the α values
- scatter of unmasked vs masked median per pair
- `delta_median` by camp
- per-model invalid and `n/a` rates

**V1, outlet × camp map:** see the mock-up
(https://claude.ai/artifact/5Hv5ZrLU8WigNWxxgNzUqe, invented values).
- Cell value = outlet score for the camp minus the all-outlet mean for that
  camp.
- Outlet score for a camp = mean over the outlet's articles of the per-article
  mean of pair medians for entities in that camp. One article counts once.
- **Colour:** diverging around 0, on a fixed scale shared across figures.
  **Size:** number of articles. **Hatched:** the 90 % bootstrap interval
  includes 0. **"—":** fewer than 3 articles.
- Rows are grouped by publisher. Clicking a column shows the per-outlet
  drill-down (dot and interval).
- Toggles: condition (unmasked / masked) and score (median, mean, or one
  model).

**V2, visibility vs depiction:**
- one point per outlet
- x = the yes camp's share of mentions among yes and no mentions (from
  `mentions.parquet`, no LLM involved)
- y = centred tone toward the yes camp minus centred tone toward the no camp
- shape by publisher

**Pair explorer:**
- a table of pairs filterable by outlet, entity and camp
- each row shows the 6 labels, the aggregates, the cues and the quotes of each
  model
- rows where the models disagree by 2 points or more are listed first: this is
  where codebook flaws show

### 6.2 The local page
- `viz/tone/index.html`, versioned, with no data in it. Plain HTML, CSS and JS
  with inline SVG: no build step, no framework, no CDN. Light and dark themes.
- `scripts/11_serve_tone_viz.py [--port 8000]`:
  1. builds `data/interim/tone_viz/data.json` from the local parquet files and
     the diagnostics JSON;
  2. serves `viz/tone/` at `http://localhost:8000/`, mapping `/data.json` to
     that file;
  3. binds to `127.0.0.1` only.
- `data.json` holds quotes, which are article excerpts. It lives under
  `data/interim/` (gitignored) and is never committed or published. The page
  is for local exploration only.

### 6.3 Figures for the report
The localhost page is for exploring. Every figure that goes into the report is
rendered by `scripts/12_tone_figures.py` (matplotlib, fixed seed) from the
same parquet and JSON files, so it can be rerun end to end, as `CLAUDE.md`
requires. Those figures carry no quotes.

## 7. Code layout

| Path | Role |
|---|---|
| `docs/tone_codebook.md` | codebook = system prompt |
| `src/mediapos/remote_inputs.py` | fetch and check inputs (upload session) |
| `src/mediapos/tone_llm.py` | prompt building, masking, `leak_count`, response validation, keys, aggregation rules (pure functions) |
| `src/mediapos/tone_store.py` | Supabase: existing keys, upsert of calls, run rows |
| `src/mediapos/camps.py` | builds `a631_camps.csv` from Swissvotes, Wikidata P102 and the manual rows |
| `scripts/08_score_tone_llm.py` | `--pilot 30`, `--all`, `--replicates 50`, `--concurrency N`, `--dry-run` (builds prompts, calls nothing) |
| `scripts/09_fetch_tone_results.py` | Supabase → local parquet |
| `scripts/10_tone_diagnostics.py` | § 5 |
| `scripts/11_serve_tone_viz.py`, `viz/tone/index.html` | § 6.2 |
| `scripts/12_tone_figures.py` | § 6.3 |
| `tests/test_tone_llm.py` | masking (offsets, overlaps, last-to-first), `leak_count`, quote check, key determinism, aggregation (`n/a` majority, `n_valid < 2` → null, median of 3) |

Python dependencies, added with `uv add`: `openai` (already there; OpenRouter
is OpenAI-compatible), `supabase`, `krippendorff`, `matplotlib`.

## 8. Phases

| Phase | Where | Done when |
|---|---|---|
| P0 Inputs and tables | local, separate session | bucket checked, tables created |
| P1 Codebook and prompt | local | `--dry-run` prints 3 full prompts (one unmasked person, one masked person, one masked organisation) for review |
| P2 Scorer and tests | local | tests pass; 1 pair × 6 calls written to Supabase and read back |
| P3 Pilot | local | 30 pairs stratified by outlet, kind and mention count, × 6 calls; the user reads every output; codebook frozen at 1.0 |
| P4 Full run | remote Claude Code session | 18,462 rows in `tone_calls`, errors listed |
| P5 Replicates | remote | 300 rows with `replicate = 1` |
| P6 Diagnostics | local | § 5 printed and read; go / no-go recorded |
| P7 Visualisation | local | localhost page and report figures |

**Remote session prerequisites:**
- environment variables `OPENROUTER_API_KEY`, `SUPABASE_URL` and
  `SUPABASE_SECRET_KEY`, and never `SUPABASE_CONNECTION_STRING`;
- network access to `openrouter.ai` and `*.supabase.co`;
- the branch pushed to GitHub.

The session runs `uv sync`, then `scripts/08_score_tone_llm.py --all`, then
`--replicates 50`. Both are resumable, so a restart needs only the same
command again.

## 9. Open points
- The colour scale range for V1 and the 3-article threshold are set from the
  real distribution, once, and then fixed.
- Starting concurrency per model, set from the pilot's 429 rate.
- Whether `qwen3.8-flash` behaves on German political text is only known after
  the pilot. If it fails the instrument-health bar, `openai/gpt-6-luna` is the
  stand-in.
