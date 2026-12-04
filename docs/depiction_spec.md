# Spec — how each outlet depicts each actor of the 2021 votes, item by item, name masked

**Status:** draft, 2026-12-04. **Slice:** the 13 federal proposals voted in
2021, German and French: the 3,024 vote articles and the 24,536
(article, entity) pairs from `docs/ner_spec.md`. **Follows** the A-631 run of
`docs/tone_llm_spec.md`, which failed both of its bars (α = 0.550, name effect
β = −0.079, with a CI that excludes 0). Three decisions were taken on
2026-12-04 before this spec:

1. **No human labels.** Validity against readers stays unmeasured, and the
   report says so.
2. **The codebook is reworked into items** (`docs/depiction_codebook.md`, v2):
   narrower questions, each one about something visible in the text, and a
   score computed from them by a fixed rule.
3. **The masked condition is the primary score.** Unmasked runs on a sample
   only, to measure the name effect.

## 1. What we measure, and what we cannot claim

**The construct.** For an (article, entity) pair: how the whole article
presents the entity to a reader. The construct is unchanged from v1 (memory:
reader perception, not the actor's stance). What changes is how it is asked.

**Why items.** On A-631 the models mostly agreed on direction and disagreed on
thresholds:
- where all three models gave a label (2,175 pairs), 40 % split between `0`
  and a non-zero label, and 17 % had opposite signs;
- the `n/a` rate went from 1 % (Mistral) to 20 % (Haiku).

One overall label leaves each model to set its own thresholds and weights.
Separate questions ("does the journalist characterise the target?", "do others
criticise it?") remove part of that freedom.

The items also say **how** an outlet depicts an actor. Three examples:
- it gives the actor a voice, or does not;
- it relays others' criticism;
- it judges the actor in its own words.

These are separate editorial choices, and the report can compare outlets on
each of them.

**Why masked as the score.** On A-631 the name moved the median in 37 % of
pairs, with a sign by camp: models bring a prior about named actors. With the
target masked, a model judges only what the text says. Masking is incomplete:
our mentions do not catch every description, so `leak_count` measures what
remains (§ 3.4).

**What this run can show.**
- whether three models from three labs agree, item by item and on the score;
- the size of the name effect on a sample, as a measured quantity;
- differences between outlets in how they depict the same camps, item by item;
- **one external check:** for organisations that issued a voting
  recommendation, the model's `position` item against the recommendation
  recorded by Swissvotes.

**What it cannot show.** Validity against human readers. Three agreeing models
may share a bias. A gap between outlets is a difference in depiction, never
evidence of intent, influence or contagion.

**Out of scope:** votes other than 2021, the outlet–actor graph, latent
positions.

## 2. Inputs

All local, from the NER run (`data/interim/ner/`, gitignored):

| Source | Content |
|---|---|
| `table_article_entities.parquet` | the 24,536 pairs: `id, entity_id, vote_id, language, mentions, role` (17,901 de, 6,635 fr) |
| `mentions_linked.parquet` | 49,228 spans: `id, start, end, mention, entity, type`, the offsets used for masking |
| `table_entities.parquet` | `entity_id, qid, label_de, label_fr, type, actor_code` |
| `table_vote_entities.parquet` | `recommendation`, `party_recommendation` per (vote, entity), used for camps |
| `data/corpus/parquet/<quarter>.parquet` | the article text, checked against `data/out/continuous_pull_manifest.json` (sha256) |

At start-up, `text[start:end] == mention` is checked for every span. Any
mismatch stops the run before its first call. The proposal titles (`title_de`,
`title_fr`) come from `data/interim/ner/articles.parquet`.

**Camps** (for the analysis only, never for scoring):
- for organisations, `vote_entities.recommendation`;
- for persons, `party_recommendation`;
- everything else has no camp.

Camps never come from a model's `position` item: that would draw the camp from
the call that also scores the depiction.

## 3. Scoring

### 3.1 Unit and volume

| Part | Pairs | Calls (× 3 models) |
|---|---|---|
| masked, every pair | 24,536 | 73,608 |
| unmasked, stratified sample (language × outlet × `role`, seed 0) | 3,000 | 9,000 |
| replicates, masked, stratified sample | 300 | 900 |
| **total** | | **83,508** |

**Projected cost.** About 27,800 calls per model. The assumptions are about
2,700 input and 350 output tokens per call, at the cheapest ZDR prices in
§ 3.2. That gives:
- Mistral about $17;
- Gemini about $17;
- DeepSeek $2–7;
- **about $35–40 in total.**

The pilot measures the real tokens and cost, and the projection is posted
before the full run.

**Hard cap: $60**, enforced by `entity_run.Budget` (a reserve per call in
flight). Hitting the cap stops the run, and the partial run is reported as
such.

### 3.2 Models

Three labs, all through OpenRouter, every call routed with
`{"zdr": true, "data_collection": "deny", "sort": "price"}` (zero data
retention: the Swissdox condition):

| Slot | Model | ZDR endpoints on 2026-12-04 | $ / M tokens in / out (cheapest ZDR) |
|---|---|---|---|
| `deepseek` | `deepseek/deepseek-v4.1-flash-1017` | third-party hosts | 0.02–0.05 / 0.20–0.48 |
| `mistral` | `mistralai/mistral-small-2603` | Mistral | 0.15 / 0.60 |
| `gemini` | `google/gemini-3.1-flash-lite` | Google | 0.125 / 0.75 |

**Why these three:**
- They come from three labs, and all accept `temperature` 0. Haiku 5.5 and
  GPT-6 Luna do not.
- DeepSeek passed the NER gate, and Mistral Small was one of the A-631 models,
  so the agreement of v1 and v2 can be compared on one shared model.
- All three run on one code path, the `entity_run` OpenRouter client.

**Settings, the same for all three:**
- reasoning off;
- `temperature` 0;
- `max_tokens` 700;
- structured output with the codebook's JSON schema.

`served_model`, `provider`, token counts and `usage.cost` are stored for every
call.

**ZDR availability** comes from OpenRouter's public list
`GET /api/v1/endpoints/zdr`, read on 2026-12-04. `google/gemini-2.5-flash-lite`,
in an earlier draft, has no ZDR endpoint. P0 reads the list again and sends one
call per model.

**Stand-in:** `openai/gpt-6-luna` (ZDR via OpenAI and Azure, no
`temperature`). It replaces a model that has no ZDR endpoint at P0 or that
fails the instrument-health bar (§ 5). The swap is recorded in the report.

### 3.3 Prompt

- **System:** `docs/depiction_codebook.md` from `## The task` to the end,
  verbatim. `codebook_sha` = sha256 of that text.
- **User:** a fixed template, with `prompt_sha` = sha256 of the template:
  ```
  Proposal: {proposal_title}
  Target: {target}
  Type: {kind}
  {spellings_line}

  Article:
  {text}
  ```
  - `proposal_title` is the title in the article's language.
  - **masked:** `target` is `Person A` / `Organisation A` in German, and
    `Personne A` / `Organisation A` in French. There is no `spellings_line`.
  - **unmasked:** `target` is the most frequent spelling in the article, and
    `spellings_line` reads `Also referred to as: …`.
- Prompts are kept byte for byte: they are part of the cache keys. **No prompt
  example with article text** appears in a log, a committed file or the PR.

### 3.4 Masking

- **Spans:** every span of the target in the article, from
  `mentions_linked.parquet`.
  - Overlapping spans are merged, then replaced from last to first.
  - A French elision is kept: `l'UDC` becomes `l'Organisation A`.
- **Only the target is masked.**
- **`leak_count`:** occurrences, after masking, of the target's surname (for a
  person) or of any of its spellings of three or more characters, matched on
  word boundaries. It also counts:
  - for a party, its Wikidata labels in de and fr;
  - in compound words, an abbreviation of two or more capitals followed by `-`
    (e.g. `SVP-Nationalrat` when the target is the SVP).

  Masking measures a **lower bound** of the name effect.

### 3.5 Validating each call

A call is **valid** when all of these hold:
1. it parses against the schema, every value is in its closed list, and
   `overall` is `"n/a"` exactly when `prominence = passing`;
2. every item with a non-empty value has a quote;
3. every quote is found verbatim in the text that was sent, after collapsing
   whitespace and ignoring U+00AD (soft hyphen).

An invalid call keeps its raw response, takes `error`, and counts in the
health checks. A **failed quote check voids only its item** (set to null), not
the whole call; voided items are counted by item and by model.

### 3.6 From items to scores (fixed before the run)

Each item maps to a signed value in [−1, 1]:

| Item | Mapping |
|---|---|
| `journalist`, `competence`, `integrity`, `headline_frame` | −1 / 0 / 1; `none` → absent |
| `others` | `criticism` −1, `praise` 1, `both` 0, `none` absent; a `rebuttal` halves a −1 to −0.5 |
| `outcome` | `failure` −1, `success` 1, `mixed` 0, `none` absent |

- **`index`** (the main score of a call) = the **unweighted** mean of the item
  values that are present (equal weights, decided before the run). It is null if none is present or if `prominence = passing`.
- **Per pair:**
  - `index` = the median of the 3 models' indexes, null if fewer than 2 are
    non-null; the mean is kept alongside;
  - `overall` is aggregated as in v1;
  - each item gets a majority value (2 of 3), else `split`.
- **Items that fail their agreement bar** (§ 5) are dropped from `index` by
  the same rule, applied once and recorded.

  This selects on agreement between models, never on the outcome. It is still
  a choice made after seeing the data, so the report shows the index with all
  items as well.

### 3.7 Execution

- **Code:** the `entity_run` model layer (disk cache keyed by request and
  attempt, `Budget`, retries), and the NER's ZDR routing.
- **Concurrency per model:** deepseek 32, mistral 16, gemini 32, tuned in the
  pilot.
- **Order:**
  1. masked, every pair, sorted by vote then outlet, so a partial run already
     covers whole votes;
  2. the unmasked sample;
  3. the replicates.
- **Detached:** `setsid nohup … > data/interim/depiction/logs/<phase>.log`.
  The log holds counts, ETA and spend, never text.
- **Stored as it goes, resumable:**
  - **What is written:** every answered call is appended at once, as one
    JSON line, to `data/interim/depiction/calls_<model>.jsonl`. The line holds
    the key, the raw answer, tokens and cost; each write opens and closes the
    file.
  - **Where:** the `entity_run.Model` cache, given the depiction work
    directory instead of the NER one. That cache path is a parameter added
    without changing the NER behaviour.
  - **On a crash, a kill or a closed laptop,** at most the calls in flight
    are lost (32 per model at most).
  - **Resume:** rerunning the same command calls only the keys that are not
    yet in the file. A failed call is never written, so it is retried.
  - **Hard crash:** on start-up, a truncated last line (a crash in the middle
    of a write) is dropped and counted in the log, instead of stopping the
    load.
  - **Budget:** `Budget` starts from `spent_so_far()` of the depiction files,
    so the $60 cap holds across restarts.
  - **Parsing and the pair table** are rebuilt from these files at each
    phase. Supabase gets them only at P5.
- **Key:** sha256 of `article_id, entity_id, model, condition, replicate,
  codebook_sha, prompt_sha`.

## 4. Persistence

- **Locally:** `data/interim/depiction/` (gitignored) holds:
  - the calls, with their quotes;
  - the parsed items;
  - the pair table.
- **Supabase,** one new migration `supabase/migrations/<ts>_depiction.sql`, with
  **no quote and no text**:
  - `depiction_calls`: key, ids, model, condition, replicate, shas, the item
    values, `index`, `overall`, `leak_count`, `error`, tokens, cost;
  - view `depiction_pairs`: one row per (article, entity, condition,
    replicate) with the per-model and aggregated values. This is the same rule
    as § 3.6; it is checked against the Python aggregation.
- Written by upsert and read back identical, as for the NER tables.

## 5. Diagnostics, read before any outlet comparison

Phase `checks` of `scripts/23_depiction.py` writes `data/out/depiction.json` (no text). Every
bootstrap uses seed 0. The bars are set here, before the run:

| Check | Measure | Bar |
|---|---|---|
| **Agreement on the score (gate)** | Krippendorff's α, interval, 3 models, masked `index`, **per language** | α ≥ 0.667 in de **and** fr to use the index; ≥ 0.80 reliable |
| Agreement per item | α (nominal for `prominence`, `voice`, `others`, `position`; ordinal for the rest), per language | an item below 0.667 leaves the index (§ 3.6) and is reported but not used |
| Agreement on `overall` | α ordinal, masked, per language | reported, compared with v1's 0.561 (masked, A-631) |
| Name effect | on the unmasked sample: share of pairs whose `index` changes; regression `delta ~ masked + entity + outlet` with SEs clustered by pair; by camp, with a bootstrap CI | **reported, no longer a gate**: the score is masked |
| Leakage | share of masked calls with `leak_count > 0`; the outlet comparison recomputed without them | reported; above 5 %, the outlet figures are shown both ways |
| **External check** | organisations with a Swissvotes recommendation (`yes`/`no`) and majority `position` ≠ `unstated`: agreement with the recommendation | reported with its n; below 0.80 means the models misread positions, and the report says so |
| Stability | per model, replicate 0 vs 1, α on `index` | a model below the inter-model α is flagged |
| Instrument health | per model: invalid rate, quote-voided items, `passing` share, value distribution per item | a model with > 10 % invalid calls is excluded and replaced by its stand-in |

**If the gate fails** (in either language):
- the depiction does not weight the graph in that language;
- the figures are still produced, marked exploratory;
- a DEVLOG entry records the negative result.

## 6. Results and figures

From the local files, by `scripts/24_depiction_figures.py` (matplotlib, seed 0,
no quotes):
1. **Instrument panel:**
   - α per item and per language;
   - masked vs unmasked `index` on the sample;
   - `delta` by camp;
   - health per model.
2. **Outlet × camp, per vote and pooled:**
   - the cell is the outlet's masked `index` for the camp minus the all-outlet
     mean;
   - one article counts once;
   - hatched where the 90 % bootstrap interval contains 0;
   - "—" below 3 articles.
3. **Outlet × item:** for the yes and no camps, the share of pairs with a
   voice, with others' criticism, and with a journalist judgement. This is the
   decomposition that a single label could not give.
4. **Participants vs third parties:** the same outlet profiles split by the NER
   `role`.

The local exploration page reuses `viz/tone/` with the v2 fields. Its data
holds quotes, lives under `data/interim/`, and is never committed or
published.

## 7. Code layout

| Path | Role |
|---|---|
| `docs/depiction_codebook.md` | codebook v2 = system prompt |
| `src/mediapos/depiction.py` | masking, `leak_count`, prompt, schema, validation, item mapping, aggregation (pure functions) |
| `scripts/23_depiction.py` | phases `inputs`, `pilot`, `masked`, `unmasked`, `replicates`, `store`, `checks`, `report` |
| `scripts/24_depiction_figures.py` | § 6 |
| `tests/test_depiction.py` | masking (overlaps, elision, last to first), `leak_count`, quote check, item mapping, `index` rules, key determinism |
| `tests/fixtures/depiction_cases.json` | the 8 invented worked cases as short invented articles with their expected items |

**Reused:** `entity_run.Model`, `Budget` and the ZDR routing;
`tone_llm.py`'s masking and quote check, called rather than copied where the
behaviour is the same. `pytest -q` passes before every commit that touches
`src/`.

## 8. Phases

| Phase | Done when |
|---|---|
| P0 Inputs and endpoints | spans checked; the 3 ZDR endpoints answer; `--dry-run` writes 3 prompts to `data/interim/depiction/` for review (not committed) |
| P1 Fixtures | each model reproduces the 8 invented cases; the expected items are matched on ≥ 80 % of items, per model |
| P2 Pilot | 60 pairs (30 de, 30 fr), stratified by outlet, `role` and mentions, × 3 models, masked. Gate: invalid ≤ 10 %, quote-voided items ≤ 10 %, α on `index` reported. Cost projection posted. Codebook frozen at 2.0 |
| P3 Masked | 73,608 calls, errors listed |
| P4 Unmasked sample, replicates | 9,000 + 900 calls |
| P5 Store | migration applied with `--pooler aws-1-eu-west-1.pooler.supabase.com`; read back identical |
| P6 Checks | § 5 printed and read; go / no-go per language recorded |
| P7 Figures, DEVLOG, PR | |

**What P2 can and cannot do.** The pilot can fix mechanics: the schema, the
quote rule, `max_tokens`, and wording that breaks parsing. The fixtures in P1
are invented and written by us: they test whether a model follows the codebook,
not whether its reading matches a human's. Without human labels, no step of
this spec measures validity.

## 9. Limits, stated in the report

- No human labels: validity is unmeasured; agreement is not accuracy.
- Masking misses descriptions our mentions do not cover (lower bound).
- The masked target still carries context: its role, its quotes and its party
  colleagues stay named. Masking removes the name, not the identity.
- The `index` weights each item equally. That is a choice, not a finding.
- The corpus inherits the vote filter's recall (0.849) and the NER's
  unmeasured recall, and syndicated copies are not deduplicated.
- 2021 only: 13 proposals.
- Language and region: German and French pairs are scored by the same
  codebook, but every comparison is made within a language first.

## 10. Open points

- The colour range and the 3-article threshold are set once from the real
  distribution, then fixed.
- **Item weights: equal (decided 2026-12-04).** No item, `journalist`
  included, weighs more than another in `index`. A different weighting can
  only be a labelled exploratory variant, outside the verdict.
