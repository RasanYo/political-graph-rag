# Relevance-method test: which technique tells "about the vote" well enough?

Status: spec, fixed before any method is run · Branch: `exp/relevance-method-test`
· TODO: "Profile monthly article counts per outlet around each vote"

## Why

Step 3 of the board counts, for each vote and each outlet, the articles
**specifically about that vote**, month by month. A regex on the vote's name
catches passing mentions too: on A-631 it found 1,086 German articles, and only
343 survived Haiku plus a hand review. Before running a method across 168 votes,
~15 outlets and 19 years, we test which method is cheap enough and still
good enough, against verdicts we already have.

The purpose is **counts and their curves per outlet**, not a perfect article
list. A constant error only scales the curves. An error that differs between
outlets creates differences that are not there. The bar below says so.

## Input

One parquet in the private Supabase bucket `tone-inputs`, prefix
`a631_relevance_test/`, with its manifest. Fetch it with
`mediapos.relevance_test_inputs.fetch_relevance_test_inputs(dest)`, which checks
the sha256 and the row count. Staged by `scripts/15_stage_relevance_test.py`.

1,086 rows, every A-631 German article whose headline, subhead or body matches
`mediapos.preprocess.VOTE`. Columns: `id, medium_code, medium_name, pubtime,
rubric, doctype, char_count, head, subhead, body, captions, boxes, text,
n_vote_mentions, vote_in_head, haiku_label, tier, action`.

- `haiku_label`: the old Haiku label (`mediapos.relevance`, first 4,000 body
  characters only). 473 `related`, 613 `not_related`.
- `tier`, `action`: the hand review, which covers **exactly** the 473 Haiku
  labelled `related`. Empty for the other 613.

## Gold standard

- **Positive** = `action == "keep"` (343): tiers `A_main`, `A_headline_only`,
  `B_important`, `C_side`.
- **Negative** = `action == "remove"` (130): `D_framework` (EU agreement,
  not the vote), `D_passing`, `D_roundup`, `E_page`.
- **Strong subset**: the gold minus `A_headline_only`. Those 222 were kept on
  their headline alone, so they are the weakest verdicts. 121 positives,
  130 negatives.

Known limits, stated in every output: one vote, German only, 2020 only, and the
gold set is conditioned on the old Haiku label. Recall among the 613 unreviewed
articles cannot be measured here.

## Methods

The method definitions, rules, reference text and thresholds below are fixed now.
They are not tuned after reading results. Anything added later is reported as
exploratory and does not enter the verdict.

**M0 — old Haiku label (baseline).** `haiku_label == "related"`. On the gold
set, recall is 1 by construction and precision is 343/473. It is reported only
as the reference point.

**M1 — keyword rule.** Positive if any of:
- the vote is named in the headline or subhead (`vote_in_head`);
- `VOTE` matches within the first 500 characters of `body`;
- `n_vote_mentions >= 3`.

Also report, for information only, precision and recall of `n_vote_mentions >= k`
for k = 1…6.

**M2 — embeddings.** `BAAI/bge-m3` dense vectors through `sentence-transformers`,
`max_seq_length = 2048`, normalized. Record the model revision hash. Article
input: `text`. Reference input, verbatim:

> Die Begrenzungsinitiative (Kündigungsinitiative) der SVP, «Für eine massvolle
> Zuwanderung», über die am 27. September 2020 abgestimmt wurde: die
> Abstimmungskampagne, ihre Akteure und Argumente, das Ergebnis, und die
> Personenfreizügigkeit mit der EU, soweit sie diese Abstimmung betrifft.

Score = cosine similarity. Report ROC AUC on the gold set. The threshold is
chosen by 5-fold stratified cross-validation on the gold set, seed 0, maximizing
F1 on the training folds. Report **out-of-fold** predictions only.

**M3 — LLM on the full text.** `claude-haiku-5-5`, with the `SYSTEM` prompt and
`LABEL_FORMAT` from `mediapos.relevance` unchanged, but the user message carries
headline, subhead and the **whole** body, with no 4,000-character cut. This
isolates the one known flaw of M0. One call per article on all 1,086 articles,
thinking disabled, effort low, as in `label_one`. Cache labels by id and prompt
hash. Hard cost cap: stop if the run passes $2.

## Metrics

For each method, on the full gold set and on the strong subset:

- precision, recall and F1 of the positive class, each with a 95% bootstrap CI
  (2,000 resamples, seed 0);
- **overall count error** = (predicted positives − gold positives) / gold
  positives;
- **per-outlet count error**, the same per `medium_code`, for every outlet with
  ≥ 20 gold articles (14 outlets);
- **weekly curve fit**: Pearson r between gold-positive and predicted-positive
  counts per ISO week, overall and for the 14 outlets;
- on the 613 unreviewed articles, the number each method labels positive. This
  is descriptive only.

## The bar: "sufficient for our purpose"

A method is **sufficient** if, on the full gold set, all four hold:

1. precision ≥ 0.85;
2. recall ≥ 0.85;
3. |overall count error| ≤ 0.10;
4. every outlet with ≥ 20 gold articles has |count error| ≤ 0.25.

If a method passes on the full gold set but fails criterion 1 or 2 on the strong
subset, the verdict says so. Its pass then rests on headline-only verdicts.

**Verdict rule:** the cheapest sufficient method wins, in the order M1 < M2 < M3.
If none passes, the verdict is "none sufficient". It names the closest method
and the criteria it failed.

## Deliverables

- `scripts/16_relevance_method_test.py`: fetch, run every method, compute every
  metric, write the outputs. It reruns end to end from the bucket, with seed 0
  everywhere.
- `data/out/relevance_method_test.json`: config (model ids and revisions,
  prompt hash, thresholds, seed), input manifest sha256, every metric, the
  verdict, cost and runtime.
- `data/out/relevance_method_test_labels.parquet`: one row per article, with
  `id`, `medium_code`, gold fields, and each method's score or label. **No
  text.**
- New dependency through `uv add sentence-transformers`. Never pip.
- A `DEVLOG.md` entry, in English, format from `.claude/commands/devlog.md`. If
  no method passes, it is a negative result and is logged as one.
- The TODO line for this test, marked `[x]` and dated under `## Done`.
- A PR from `exp/relevance-method-test` into `develop`.

## Guardrails

- No article text in any committed file, log line or PR text. Licensed corpus.
- Keys stay in `.env`. The remote run needs `SUPABASE_URL`,
  `SUPABASE_SECRET_KEY` and `ANTHROPIC_API_KEY` only.
- Nothing fixed above is changed after seeing results. A change is a new,
  labelled, exploratory run.
- The verdict concerns this slice. It does not cover French text, other years
  or other votes. The step 3 precision for the report still comes from a
  stratified hand-labelled sample.
