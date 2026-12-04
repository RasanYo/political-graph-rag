# Entities in the vote-filtered articles, linked to Wikidata

Status: spec, fixed before any run · TODO: "Extract entities, link them to
Wikidata, and tag each as vote actor or other" · Follows
`docs/vote_filter_spec.md` and the A-631 prototype (DEVLOG 2026-11-04).

## Why

The outlet–actor graph needs, for every kept article, **who is named and how
often**, with one node per actor across languages: *SVP*, *UDC* and *Swiss
People's Party* are one Wikidata QID. If the French and German names stay
apart, the graph splits along the language border and every position
downstream measures region. This step produces the edge weights of that graph.

The A-631 prototype (German, one vote) showed the method: inline tagging by an
LLM, name resolution inside the article, Wikidata linking, merge by QID. It
has never run in French, and nothing from it is reproducible yet (no seed, no
manifest). This spec turns it into a run over the whole filtered set.

Decisions taken by the user before this spec:

- **Model:** a small, fast model through OpenRouter. The Swissdox licence
  question is settled: the user confirmed that Swissdox knows the project
  sends text to LLMs, whatever the provider. Zero-data-retention endpoints
  only.
- **Full text:** headline, subhead and the whole body, no truncation.
- **No hand-labelled sample.** No precision or recall is measured. The checks
  below are agreement and consistency checks, and every output says so.
- **Scope: the votes of 2021 only** (decided before any run, to save time):
  4 voting days, 13 proposals. The other years of the vote filter (2020,
  2022–2024) are not processed in this run.

## Input

- The articles of `article_votes` (Supabase) whose `voting_day` is in 2021,
  i.e. the vote-filter labels accepted by the user
  (`data/out/vote_filter.json`, `user_decision`): **3,024 articles**, 2,074
  German and 950 French, the 15 outlets. The article–vote mapping already
  exists, so no new window is drawn: each article keeps the filter's window,
  56 days before to 3 days after its voting day (published 2021-01-10 →
  2021-12-01).

  | Voting day | Proposals (kept articles) |
  |---|---|
  | 2021-03-07 | 638 Verhüllungsverbot (326), 639 E-ID (168), 640 Indonesia FTA (122) |
  | 2021-06-13 | 641 Trinkwasser (117), 642 Pestizide (92), 643 Covid-19 law (173), 644 CO2 law (495), 645 PMT anti-terror (135) |
  | 2021-09-26 | 646 99 % initiative (172), 647 Ehe für alle (345) |
  | 2021-11-28 | 648 Pflege (183), 649 Justiz (104), 650 Covid-19 law, 2nd revision (592) |

- Text from the quarterly Parquet files of the continuous pull, checked
  against `data/out/continuous_pull_manifest.json` (sha256). Captions, boxes
  and notes are left out.
- Size, measured: 12.9 M characters (mean 4,438 de, 3,849 fr; max 29,266).

## What counts as an entity

Two types, as in the prototype: **person** and **organisation** (parties,
associations, companies, authorities, committees, media). Places, events,
laws and proposals are not entities here. A party named as an adjective
("die SVP-Basis", "l'aile UDC") counts as a mention of the party.

## Method

### 1. Tagging

- The existing inline method (`mediapos.ner`): the article is cut into pieces
  of 400 words; the model returns each piece with `<e id="P1">…</e>` /
  `<e id="O1">…</e>` tags; ids carry across pieces through a running name
  table; the tagged text is aligned back on the original, and passages the
  model dropped are re-tagged (depth 2). Taking a list of names and searching
  for it in the text is **not** retried (it failed on A-631).
- The prompt is made bilingual (German and French examples, invented). Its
  hash is recorded; it is frozen before the full run.
- Temperature 0, or the provider's lowest setting.

### 2. Model

Candidates, cheapest output first (OpenRouter prices of 2026-12-04, per
million tokens, input / output). Output price dominates: inline tagging
writes the text back.

| Order | Model | in / out |
|---|---|---|
| 1 | DeepSeek V4.1 Flash, snapshot `1017` | $0.02 / $0.20 |
| 2 | Gemini 2.5 Flash-Lite | $0.10 / $0.40 |
| 3 | Claude Haiku 5.5 (Anthropic API, the A-631 reference) | $0.10 / $0.50 |

**Technical gate**, on a fixed slice (seed 0): 100 German and 100 French
articles drawn from the 2021 set, stratified by outlet. A candidate passes
if, on the slice:

1. ≥ 99 % of the pieces come back with well-formed tags;
2. ≤ 1 % of the characters are lost after alignment and re-tagging;
3. it agrees with the reference model (Haiku) on the set of entities per
   article (normalised mention strings, both types): F1 ≥ 0.80, in each
   language separately;
4. it agrees with Haiku on the participant / third-party role (section 5b),
   over the entities both models found in the same article: Cohen's κ ≥ 0.60,
   in each language separately.

The first candidate in the order that passes runs everything. Criteria 3 and 4
are **agreement with another model, not accuracy**. Haiku is the reference
because it is the method kept on A-631, not because it was measured correct.
If none passes, there is no full run; the result is logged and the decision
returns to the user.

### 3. Names inside an article

The prototype's resolution (`mediapos.actors`): a bare surname or a short
name is attached to the full name given earlier in the same article; titles
are stripped. Extended to French: French titles (conseiller fédéral,
conseillère nationale, président·e de parti, …) and French stop words. No
resolution across articles before linking.

### 4. Wikidata linking

The prototype's linker (`mediapos.linking`): rule, then the LLM, then a second
search under the official name; merge by QID. Kept from A-631:

- a Wikidata class (P279) is never an actor;
- a place without a seat is never an organisation;
- no `maxlag` on reads; an error response is never cached as an empty result.

The LLM step of the linker uses the chosen tagging model. Searches run in
German and in French; a QID found in either language is the node.

### 5. Participant in the vote, or third party

The end product is, for each vote of 2021, the entities named in its articles,
each marked as **participant** in that vote or **third party** (only
mentioned). Participation is judged per vote, not once per entity: the SVP
can campaign on one proposal and only be cited on another.

Two sources, kept apart in the outputs and combined by a fixed rule:

**a. Recommendation (structural, per entity × proposal).** The organisation
issued a voting recommendation on that proposal in `party_recommendations`
(Swissvotes: parties, associations, conferences). Matched through
`actors.wikidata_qid`, which this run fills (it is empty so far; a QID is
written there only when linking found it, never guessed).

**b. Role in the article (per entity × article).** After linking, one call per
article, with the same model: the article (full text) and the list of its
linked entities. For each entity, the model answers:

- `participant`: in this article the entity acts in the campaign of the
  article's proposal: it takes or defends a position on it, campaigns,
  belongs to a campaign or initiative committee, issues a recommendation, or
  as an authority (Federal Council, Parliament, a department) presents or
  defends the proposal;
- `third_party`: it is mentioned, quoted on something else, or concerned by
  the topic, without acting in the campaign (for example an expert cited on
  the facts, a company affected by the law, a foreign government).

Invented examples in the prompt, no corpus text. Structured output: one label
per entity id of the list.

**Rule, per entity × proposal:** **participant** if (a) holds, or if (b) labels
it `participant` in at least one article about that proposal; **third party**
otherwise. The number and share of its articles labelled `participant` are
kept beside the label, so a stricter threshold can be applied later as a
labelled exploratory choice, never silently.

Persons who are members of a recommending party (Wikidata P102) are **not**
participants by membership alone: membership is stored as a separate field.
The rule is fixed here; it is not tuned on the results.

## Checks (no hand labels)

All reported, none of them used to tune anything:

- **Link rate:** share of mentions under a QID, per language and per type.
- **Cross-lingual nodes:** for each party of `public.actors`, whether its
  German and French mentions land on the same QID, and its mention count per
  language. A party seen in one language only, or under two QIDs, is listed.
- **Region diagnostic, first look:** the share of entities seen in one
  language only, overall and among participants. This is not the confounder
  analysis, only its first number.
- **Roles:** per vote, the participants and third parties with their counts;
  every organisation with a recommendation on a proposal and at least one
  mention in its articles is a participant (by the rule); the share of those
  that the article role (5b) also finds is reported, as a consistency check
  of 5b against Swissvotes.
- **Totals:** mentions per article sum to the counts; every article id is in
  `article_votes`.

## Outputs

- `scripts/22_ner.py`: slice, gate, full run, linking, tagging, checks;
  reruns end to end from `article_votes` and the corpus manifest, seed 0.
- `data/interim/ner/` (gitignored): tagged pieces cache, mentions with
  character offsets and surface strings. **Never committed.**
- Supabase, no text:
  - `entities`: QID, labels de/fr, type, actor code if any (`public.actors`),
    party QID (persons, P102);
  - `article_entities`: article id, QID, number of mentions, role in the
    article (`participant` / `third_party`);
  - `vote_entities`: proposal, QID, number of articles and of mentions,
    articles labelled `participant` (number and share), recommendation on
    that proposal if any (yes / no / free / none), and the final label
    `participant` / `third_party` of section 5;
  - the outlet × entity × vote × month counts derive from these and
    `article_votes` (a view), for the 2021 votes.
- `data/out/ner.json`: config, prompt hash, model choice and gate evidence,
  checks, counts, cost and runtime.
- A `DEVLOG.md` entry; a negative result is logged as one.

## Budget

- Cost: hard cap **$20** (slice and gate included); a hard stop, not a
  warning. The model choice does not change with the cap: DeepSeek V4.1 Flash
  stays first, and the order of the candidates is unchanged. Projected for
  candidate 1: ~$1.2 (tagging ≈ 4,800 pieces of 400 words, ≈ 10 M input
  tokens with the prompt repeated per piece and ≈ 4 M output tokens; role
  calls ~$0.2).
- Time: no wall-clock cap (user decision). Concurrency adapts to rate limits.

## Limits, stated in every output

- No measured precision or recall: no hand-labelled sample, by decision. The
  gate measures agreement with Haiku, which was itself never measured.
- Linking errors are not measured either; the link rate says how much is
  linked, not how much is linked correctly.
- The participant / third-party role is a model judgment, checked only
  against Haiku and against the Swissvotes recommendations; it is not
  measured against hand labels.
- Copies of one text in several outlets (Tamedia, print/online) count once
  per outlet; nothing is de-duplicated.
- The article set inherits the vote filter's limits (recall 0.849 on one
  German vote, paired proposals undercounted: here Trinkwasser and
  Pestizide).
- One year, 13 proposals: the graph covers 2021 only, and its actors are
  those of these campaigns.

## Guardrails

- No article text in any committed file, log line, prompt example or PR text.
  Surface strings of mentions stay in `data/interim/`.
- Keys in `.env` only.
- Nothing fixed here changes after a result is seen; a change is a new,
  labelled, exploratory run.
