# Vote filter: keep only the articles mainly about a vote

Status: spec, fixed before any run · TODO: "Filter the 2018–2026 corpus to the
articles mainly about a vote" · Follows `docs/relevance_method_test_spec.md`.

## Why

Step 3 counts, per vote and outlet, the articles whose **main subject** is that
vote. The relevance-method test on A-631 (DE) found no method sufficient
(`data/out/relevance_method_test.json`). Its lesson decides this design: the
full-text LLM (M3) found 98 % of the positives but also kept 61–83 % of every
negative tier. The failure is a **definition** the model was never given, not
a lack of model capacity. This filter gives the model that definition.

Constraints, set by the project, not by the method:

- **No human annotation.** No new hand labels are produced for this filter.
- **Time:** 2–3 h wall clock, 6 h at most, the full run included.
- **Cost:** hard cap $30 for the whole filter: at most $5 for validation
  (prompt development, V1, V2), at most $25 for the full run.

## Input

- The corpus pulled by the continuous pull, 2018-01-01 → 2026-12-31, the 15
  outlets of `docs/outlets.md`, read through its manifest. Fields used: `id`,
  `medium_code`, `pubtime`, `language`, `head`, `subhead`, `body`.
- Every federal vote of the vote inventory with a voting day in 2018–2026, and
  for each its official and short titles in German and French (Swissvotes).

## Definition (the codebook)

An article is **about vote X** if its main subject is X: the campaign, its
actors and their arguments, polls on X, the result of X and reactions to it, or
the stakes of X as they bear on the vote.

It is **not** about X when:

| Category | Example |
|---|---|
| `passing` | X is mentioned in an article on another subject |
| `context` | The article is on a wider topic X belongs to (e.g. the EU framework agreement, not the A-631 vote) |
| `roundup` | Several proposals of the same voting day side by side, none of them dominant |
| `other_proposal` | The main subject is another proposal of the same day |
| `page` | Agenda, service page, list of recommendations, results table |

**Roundups are excluded**, as in the A-631 hand review, so that A-631 stays a
valid check. The model still labels them `roundup`, so the choice can be
reversed later without new calls. The fög Abstimmungsmonitor counts them for
every proposal they cover; any comparison with the fög states this difference.

The codebook text goes into `mediapos/vote_filter.py` as the system prompt,
with one short invented example per category. No article text from the corpus
appears in it.

## Stage 1 — keyword pre-filter (recall)

1. For each vote, a keyword list in German and in French: the official title,
   the short title, and common variants (e.g. *Begrenzungsinitiative*,
   *Kündigungsinitiative*, *initiative de limitation*). The variants are
   proposed once by an LLM from the titles, then frozen in
   `data/out/vote_keywords.csv` before stage 2 runs. They are not edited after
   any stage-2 result is seen.
2. An article is a candidate for a voting day if any keyword of any proposal
   of that day matches its headline, subhead or body, and it was published
   between 56 days before and 3 days after that voting day.
3. Report the number of candidates per vote, language and outlet before any
   call is made.

## Stage 2 — LLM label (precision)

- **One call per (article, voting day)**, not per proposal. The model gets
  every proposal of the day (titles in the article's language), the headline,
  the subhead and the first *C* characters of the body, with *C* = 4,000 or
  2,000 (see Model choice). Both cuts are fixed now, before any result.
- Structured output: `{"main": <proposal id> | "roundup" | "none",
  "category": <one of the negative categories, or null>}`.
- The article is positive for vote X if and only if `main == X`.
- Temperature or thinking: off or lowest; effort low where the API offers it.
- Labels are cached by (article id, voting day, model, cut, prompt hash), so
  an interrupted run loses nothing and a changed prompt relabels everything.
- For Anthropic models the system prompt is marked for prompt caching. If it
  is below the model's minimum cacheable length, no saving is expected; the
  cached-token share actually obtained is written to the manifest.

### Model choice

A candidate is a (model, cut) pair: three models × two cuts, six candidates.
Models, cheapest first on input price at writing time (OpenRouter,
2026-12-04): DeepSeek V4.1 Flash, snapshot `1017` ($0.02/M), GPT-5 nano
($0.05/M), Claude Haiku 5.5 ($0.10/M). Cuts: 4,000 and 2,000 characters.

- Non-Anthropic candidates are called through OpenRouter with **zero data
  retention providers only**. If the Swissdox licence terms do not clearly
  allow sending text to a provider, that candidate is dropped before any call.
- **Budget gate**, after stage 1 and before any validation call: for each
  candidate, the projected full-run cost = number of (article, voting day)
  candidates × mean input tokens per call on the development half × input
  price, plus output tokens at the output price. Candidates projected above
  $25 are dropped. The projections are written to the manifest.
- **Rule:** among the candidates left, the one with the lowest projected cost
  that passes the bar below on the A-631 test half runs the full corpus.
- If no candidate is left after the gate, or none passes the bar, there is no
  full run: the result is logged as negative and the decision returns to the
  user.

## Validation, without new annotation

### V1 — A-631, development and test halves (the verdict)

The 473 hand-reviewed A-631 articles are split once, 50/50, stratified by
tier, seed 0. The split is saved as ids in `data/out/vote_filter_split.csv`.

- The **development half** is the only data the prompt is written and revised
  against, with Claude Haiku 5.5 at cut 4,000. At most 3 revisions; each is
  logged with its dev metrics. The same frozen prompt serves every candidate.
- The prompt is then frozen (hash recorded). The **test half** is used once
  per candidate model, after the freeze.
- Gold: positive = `action == "keep"`, as in the relevance test.
  `A_headline_only` stays positive; strong-subset metrics are reported beside.

**The bar**, on the test half, all three:

1. precision ≥ 0.85;
2. recall ≥ 0.85;
3. |overall count error| ≤ 0.10.

The per-outlet criterion of the relevance test cannot be tested on ~236
articles; per-outlet count errors are reported, descriptive only.

### V2 — agreement with a reference model (descriptive)

On 300 candidates from other votes, stratified by language × year × the
chosen model's label, a stronger model (Claude Opus 5.5) labels with the same
frozen prompt. Report Cohen's κ and positive agreement, overall and per
language. This is **agreement, not accuracy**: two models can share an error.
If κ < 0.6 in a language, the limits section says so for that language.

### V3 — the fög Abstimmungsmonitor (descriptive)

Where the fög reports publish article counts per proposal (and per outlet),
compare them with our counts over the proposals in common: Spearman ρ, and the
roundup difference stated. Used for validation only, never to tune anything.
If the reports do not give usable counts, V3 is reported as not done.

## Amendments before any result (2026-12-04)

- Script numbers 17 and 18 are taken by the continuous pull (PR #11); the
  scripts are `19_vote_keywords.py` and `20_vote_filter.py`.
- The continuous pull ended on 2026-11-30, which cut the window of the last
  voting day (2026-11-29, J+3 = 2026-12-02). Its bound moved to 2026-12-02 and
  2026Q4 was pulled again; every window of 2018–2026 is now whole. December
  2026 after the 2nd is not needed and not read.
- Licence: the Swissdox terms of use (version of 2026-07-22, clause 4) forbid
  sending the data to any LLM without written permission from Swissdox and
  UZH. The user confirmed the project's use of Anthropic models is known to
  them. The text does not clearly allow other providers, so the two
  OpenRouter models (four candidates) are dropped before any call, as this
  spec requires. Two candidates remain: Claude Haiku 5.5 at 4,000 and 2,000.

- Scope, user decision of 2026-12-04, before any stage-1 count or stage-2
  result: the filter runs on the votes of **2020–2024** only, to save time.
  Votes of 2018–2019 and 2025–2026 are not filtered in this run. A-631
  (2020) stays inside the scope, so V1 is unchanged; V2 samples among the
  2020–2024 candidates. The keyword lists were frozen for all 2018–2026
  proposals; only the 2020–2024 ones are used.

## Throughput and cost

- Before the full run, a 2-minute probe at full concurrency measures the real
  throughput under the account's rate limits; the expected run time is
  reported before launching.
- Concurrency adapts to rate-limit responses (retry with backoff, no failure).
- The validation stops at $5 and the full run at $25; each stop is a hard
  stop, not a warning. Spend, number of calls and cached-token share are
  written to the manifest.

## Outputs

- `scripts/19_vote_keywords.py`: builds and freezes the keyword lists.
- `scripts/20_vote_filter.py`: stage 1, model choice, stage 2, V1–V3; reruns end
  to end from the corpus manifest with seed 0.
- `data/out/vote_filter_labels.parquet`: one row per (article id, voting day),
  with `medium_code`, `pubtime`, `main`, `category`, model, prompt hash. **No
  text.**
- `data/out/vote_filter.json`: config, keyword hash, split hash, prompt hash,
  model choice and its evidence, V1–V3, counts per vote × outlet × month, cost
  and runtime.
- A `DEVLOG.md` entry; a negative result is logged as one.

## Limits, stated in every output

- The only measured precision and recall come from **one vote, German only,
  2020**. For French, other years and other votes, V2 gives model agreement and
  V3 an aggregate comparison, not a measured precision.
- Recall is measured only among keyword candidates; articles stage 1 misses are
  not seen.
- Per-outlet error is not measured. Differences in counts between outlets may
  partly come from the filter.
- The step 3 precision for the report still needs a stratified hand-labelled
  sample if the report is to claim one.

## Guardrails

- No article text in any committed file, log line, prompt example or PR text.
- Keys in `.env` only: `ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, and the
  Supabase keys if the corpus is read from the bucket.
- Nothing fixed here is changed after seeing a result. A change is a new,
  labelled, exploratory run that does not replace this one.
