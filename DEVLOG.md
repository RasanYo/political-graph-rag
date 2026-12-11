# DEVLOG

Trace chronologique du travail effectué, la plus récente en premier. Une entrée
par lot de travail fusionné dans `develop` qui change ce que le système *est* ou
*peut faire* — le *pourquoi* et le *résultat*, pas le détail du code (il est dans
les messages de commit).

Pas d'entrée pour une synchro de config, une coquille, un renommage, un correctif
d'un seul fichier. En cas de doute : est-ce que quelqu'un qui revient dans six
semaines aurait besoin de lire ça ? Sinon, on n'écrit rien.

Court et simple. Une entrée se lit en une minute, et si une décision a un piège,
elle le nomme — une entrée qui ne dit que du bien est une entrée inutile.

<!--
Format d'une entrée — insérée en haut, juste sous cet en-tête :

## [AAAA-MM-JJ] — [une ligne : ce que ça change, pas ce que ça touche]

**Ce qu'on voulait**
[le problème, en clair. Ce qu'on ne pouvait pas faire avant.]

**Comment on a procédé**
[les étapes, dans l'ordre où elles ont eu lieu — pas la liste des fichiers.]

**Le résultat**
[ce qui est vrai maintenant et ne l'était pas. La preuve quand il y en a une.]

**Décisions à retenir**
[les choix qu'on ne veut pas rejouer dans six semaines, avec leur raison.
Omettre si aucun.]

**Différé, volontairement**
[ce qu'on a choisi de ne pas faire, et pourquoi. Omettre si rien.]

**Commits :** `abc1234`, `def5678`
-->

---

## 2026-12-11 — Stance of every 2021 vote article toward its vote, by three LLMs: the gate fails, B and B* are exploratory

**What we wanted**

A third, independent measure of outlet bias: whether an outlet's coverage of a
popular vote pushes a reader toward yes or no. Per outlet × vote, an index
B = (pro − con) / (pro + con + 2 (neutral + mixed)), then B* = B × the vote's
position on six axes (left–right, welfare, environment, EU openness, migration,
economy), so that a yes-leaning outlet on a left vote and a no-leaning one on a
right vote land on the same side.

**How we went about it**

Spec and codebook first (`docs/vote_stance_spec.md`,
`docs/vote_stance_codebook.md`), frozen at 1.0 after the pilot. Three open
models on the Swiss AI research API (gpt-oss-120b, GLM-5.3, Kimi-K3.1-Pro)
code each of the 13 votes on the six axes and label each of the 3,024 article
× vote pairs, with structured output and a verbatim quote as evidence. The kept
label is the majority; a three-way split is excluded from B. Raw calls are
cached locally and synced to the Supabase bucket `vote-stance`, so a run that
dies resumes where it stopped (one worker restart did this mid-run). The calls
are paced at 14 requests per minute, under the key's limit of 15. Labels, axes
and the `article_stance` view are in Supabase, read back identical to the
Python tables. Scripts 28–30; notebook 06 is generated and executed by
`scripts/make_vote_stance_notebook.py`.

**The result**

`data/out/vote_stance.json` holds every § 6 number; `vote_stance_indices.*`
and `vote_stance_period.csv` hold B and B* with 90 % bootstrap intervals (2,000
draws, seed 0) for 195 cells, 192 with a B, 155 not thin. No article text,
quote or model reason leaves `data/interim`.

- **Gate: fails.** α nominal on four classes is 0.606 (de) and 0.657 (fr),
  under 0.667, so B is exploratory in both languages. Ordinal α on the value
  is higher (0.784 / 0.827): the models mostly disagree between neighbouring
  labels. GLM and Kimi agree on 83 % of pairs, gpt-oss with either on ~70 %.
- **Evidence: fails for two models.** The quote is not found verbatim in
  80 % of gpt-oss answers (it stitches passages with ellipses) and 32 % of
  GLM's (quote-mark normalisation); Kimi 0.8 %. Already visible at the pilot;
  the rule was not loosened, both models are flagged.
- **Stability: flagged for all three.** Same label on a second call for 85 %
  (gpt-oss, n 150), 85 % (GLM, n 130) and 89 % (Kimi, n 150) of the
  replicates, under the 0.90 bar.
- **Left–right axis: passes** the party-recommendation check, 9 of 11
  (0.818 ≥ 0.80). The two misses (639, 650) are votes the models put at 0.
- **fög external check: ρ 0.90 in both languages** (exact p < 1e-4, n 13),
  reported, not a gate.
- Splits stay low (6.8 % de, 5.9 % fr), invalid answers too (GLM 4.8 %, the
  others 0).

**Decisions to keep**

- max_tokens went from 1,500 / 1,000 to 8,000 after P2 (Kimi and DeepSeek
  spent the cap reasoning), then to 16,000 after the pilot (GLM truncated on
  17 % of pilot pairs). A call cut off by a lower cap is re-asked and its new
  row wins. The rule depends only on truncation, never on the answer. Both are
  recorded as deviations in the output.
- The thin threshold (5 counted articles) is provisional: § 11 left it to be
  confirmed, and it has not been.
- The codebook definitions were not edited; only its version line changed at
  the freeze.

**Deferred, on purpose**

- Any reading of B or B* as an outlet's stance. The gate failed; the numbers
  are there to be compared with the other measures, not reported alone.
- A quote matcher tolerant of ellipses and typographic quotes. It would make
  the evidence check pass for gpt-oss and GLM, which is exactly why it was not
  written after seeing the failures.

**Commits:** `4da0552`, `237d3d4`, `5dfc062`, `f6eae58`, `4046fae`, `cc43bf2`,
`a6d0319`, `be4d9d1`, `0f5aa3a`, `0623338`

---

## 2026-12-04 — How each outlet depicts the yes and no camps of each 2021 vote, in three exploratory figures

**What we wanted**

To see, per vote, whether an outlet depicts the organisations that recommended
yes more or less favourably than those that recommended no. The depiction run
had scored every pair, but nothing yet showed the two camps side by side, per
outlet and per vote.

**How we went about it**

Wrote the spec first (`docs/depiction_camp_figures_spec.md`), with the
choices that matter fixed before any figure. Organisations only, because a
person inherits their party's recommendation, which is wrong for dissenters.
The sign of `overall`, not the two-item `index`: the index is dominated by
`outcome`, so it would mostly show which camp won. A thin threshold of 10
scored pairs per camp. Then a script that counts the selected pairs per vote ×
outlet × camp, with net tone and the yes-minus-no gap, and bootstraps the
intervals by resampling articles, so that the mentions in one article move
together. Finally, a generated notebook that draws the three figures: diverging
bars, dumbbells and a heatmap.

**The result**

`data/out/depiction_camp_profile.{parquet,json}`: 630 rows, counts and shares
only. Notebook 05 holds 29 figures. All six § 7 checks pass, with their output
in PR #16. The selected counts match the spec (1,067 / 1,235 / 98). The cells
add up, and the votes sum to the pooled cells. One cell recomputed by hand
matches the table. Two runs give the same sha256 on both files.

What the figures show, labelled exploratory everywhere: per vote, almost
nothing is readable. Only 18 of the 195 vote × outlet cells have 10 scored
pairs in both camps, 7 of them on the CO2 Act. Pooled, the gap is positive in
14 of 15 outlets (Weltwoche is the exception), and its 90 % interval excludes 0
in 5 outlets, 4 of them French-speaking.

Do not read that as a finding yet. Pooling weighs votes by coverage, and a camp
that wins may be depicted more favourably (7 of the 13 votes were accepted).
The French-speaking outlets are mostly one owner. And `overall` is below the
agreement bar (α 0.54 de / 0.49 fr).

**Decisions to keep**

- No timestamp in the manifest, so that a rerun is byte-identical and the check
  can be made at all. The git commit identifies the run.
- Favourable / unfavourable are green / purple. Script 24 drew favourable in
  the no camp's blue, so the camp colours would have been reused.
- A bootstrap resample in which a camp has no scored pair is left out of that
  interval, and the manifest lists where this happens. Apart from thin cells,
  it happens once in 2,000 resamples, for SRF on the 99 % initiative.

**Deferred, on purpose**

- Persons, third parties (`camp = none`), other windows and years, and any
  formal test across outlets. With most cells thin, such a test would be
  underpowered.
- The spec's "about 69 of 334 cells" does not reproduce. The table gives 73 of
  310 yes/no cells with pairs. The § 2 counts match exactly, so the threshold
  was kept as fixed.

**Commits:** `8f7dddb`, `1ca2865`, `be8072f`, `bafffbe`

---

## 2026-12-04 — Weekly keyword-hit profile per outlet around every vote, 2018-2026

**What we wanted**

Before selecting votes, see who covers which vote and when. The vote-filter
labels cannot answer it: they stop at J-56 .. J+3 and cover 2020-2024 only.

**How we went about it**

Scanned the whole Parquet corpus with the frozen stage-1 keyword lists over
weeks -20 .. +5 around each of the 28 voting days that have a list (80
proposals), for the 15 core outlets. Per outlet and week: hits anywhere,
hits in head or subhead, and every article the outlet published (the
baseline). A notebook reads only those counts and shows them as raw counts,
timing (share of the outlet's own hits) and attention (share of its output):
heatmaps, small multiples, a ridgeline, 4-week blocks, and outlets x proposals.
Prototyped on synthetic counts while the scan ran, then run on the real ones.

**The result**

`data/out/vote_coverage_profile.parquet` (42,120 rows, no text) and its
manifest; notebook 04. Rerun from the committed script gives the same sha256.
Three consistency checks pass (head <= any <= total; the day's union lies
between the max and the sum of its proposals). 82 outlet-weeks have no article
at all: WOZ and Weltwoche holiday weeks, not archive holes.

The trap: a keyword hit is not an article about the vote. Two proposals are
inflated by short keywords that let letters follow them: E-ID (2025-09-28,
8,208 hits, 4.5 % in headlines, German only: 2,558 de vs 69 fr in weeks
-8..-1) and the film law (2022-05-15, `FiG`, 7,342 hits, 3.6 %). The two
weeklies lead attention on almost every vote, partly because their
denominator is small (36 and 64 articles a week).

**Decisions to keep**

- Keyword hits, not the vote-filter labels: wider window and every year, at
  the price of noise far from the vote. Hits in head or subhead are kept as
  the stricter signal.
- Weeks counted from the voting Sunday, not calendar months, so a vote on the
  3rd and one on the 25th line up. Months are four-week blocks that never
  straddle the voting day.
- The keyword lists stay frozen; inflation is flagged in the notebook's trust
  table, not fixed.

**Deferred, on purpose**

Fixing the over-matching keywords, and any vote-selection criterion: the next
task fixes its criteria before reading the outlets x proposals figure.

**Commits:** `76ac520`, `c593aea`

---

## 2026-12-04 — Itemised, masked depiction of the 2021 vote actors: the gate passes only for a two-item index; the six-item index fails

**What we wanted**

After the A-631 failure (one overall label, α = 0.550), measure how each
outlet depicts each actor through narrow, quoted items, with the target
masked, and see whether three models from three labs agree enough to use the
score. Spec `docs/depiction_spec.md`, codebook `docs/depiction_codebook.md`
(v2). Slice: the 2021 votes, all 24,536 (article, entity) pairs (17,901 de,
6,635 fr), single mentions included.

**How we went about it**

`mediapos.depiction` holds the pure rules (masking with French elision,
`leak_count`, prompt, schema, quote check, item mapping, aggregation; 29
tests). `entity_run.Model` gained a cache directory, a spec cache key, a
concurrency and an optional temperature, with the NER behaviour unchanged.
`scripts/23_depiction.py` ran the phases. P0: 49,228 spans checked, the three
ZDR endpoints answered. P1: the 8 invented cases, DeepSeek 34/34, Gemini 33/34.
P2 pilot (60 pairs): **Mistral Small failed the pilot gate** with 22 % of its
quoted items voided (bar 10 %): paraphrases, quotes shortened with "…",
missing quotes. No mechanical fix brought it under 10 %. With the user's
decision, it was replaced by the stand-in GPT-6 Luna: 9.2 % voided, 0 %
invalid, 33/34 on the fixtures. The spec names the stand-in only for > 10 %
invalid calls, so this swap is a recorded decision, not a spec rule. Then the
codebook was frozen at 2.0 (prompt text unchanged, sha `12c6e620da78…`), and
P3 masked (73,608 calls), P4 unmasked sample (3,000 pairs) and replicates
(300 pairs) ran. P5 stored them in `depiction_calls` and the
`depiction_pairs` view; P6 ran the checks, P7 the figures
(`scripts/24_depiction_figures.py`).

**The result**

- **Gate (α interval, masked index, 3 models): formally PASS, but only after
  the agreement rule removed 4 of the 6 items.** The rule keeps an item whose α
  is ≥ 0.667 in de and fr. Only `outcome` (0.884 / 0.878) and `competence`
  (0.690 / 0.745) stay. `journalist` (0.552 / 0.525), `others` (0.464 /
  0.400), `integrity` (0.532 / 0.617) and `headline_frame` (0.611 / 0.533) are
  dropped. The two-item index has α 0.768 [0.754, 0.784] de and 0.776 [0.747,
  0.804] fr. **The six-item index as designed fails: 0.521 de, 0.475 fr.**
- **The passing index covers few pairs:** 3,540 of 17,901 de pairs (20 %) and
  1,079 of 6,635 fr (16 %). It is dominated by `outcome`, a mostly factual
  item (won or lost) that tracks the vote result as much as the depiction.
- Other items: `voice` 0.684 / 0.694, `position` 0.624 / 0.628, `prominence`
  0.323 / 0.350. DeepSeek calls 31 % of targets `passing`, Gemini 11 %, Luna
  10 %. `overall` α 0.537 / 0.487, no better than v1's 0.561.
- Name effect, unmasked sample: on the two-item index (353 pairs with both),
  the index changes in 17 %, β = −0.003 [−0.043, 0.038]. On the six-item index
  (1,134 pairs), it changes in 47 %, β = −0.002 [−0.022, 0.017]. By camp, the
  yes camp moves −0.069 [−0.141, −0.006] when named. That is a small sample.
- External check: for organisations with a Swissvotes yes/no recommendation,
  the majority `position` agrees on 90.1 % (n = 1,664; de 90.3 %, fr 89.7 %;
  638 unstated or split). This is above the 0.80 bar.
- Stability, replicate 0 vs 1: α 0.98 (DeepSeek), 1.00 (Gemini), 0.98 (Luna).
- Leakage: 1.5 % of masked pairs (bar 5 %).
- Health: invalid calls 0.9 % / 0.04 % / 3.4 %, mostly "overall n/a without
  passing"; quote-voided items 3.9 % / 5.5 % / 3.8 %.
- Outlet × camp on the two-item index: 2 of 33 cells have a 90 % interval
  that excludes 0 (WOZ no camp, n = 7; Blick yes camp, n = 19). That is about
  what chance gives, so no outlet difference can be claimed.
- P5: 83,508 calls read back identical, and the `depiction_pairs` view
  matches the Python aggregation on all 27,836 pairs.
- Cost $48.28 for 83,508 calls plus the pilots (Gemini $39.6, Luna $7.0,
  DeepSeek $1.7). The calls took 58 min.

**Decisions to keep**

- **Read this as a negative result for the depiction construct.** The models
  agree on what is factual or near-factual (`outcome`, `voice`, the actor's
  `position`). They disagree on evaluation (`journalist`, `others`,
  `integrity`, `headline_frame`), which is what depiction means. The
  two-item index passed only through an agreement selection made after
  seeing the data. The spec allows that, but it is not the instrument we set
  out to build. It must not weight the graph as a "depiction" score.
- Mistral was replaced on voided quotes, not on invalid calls. The v1/v2
  comparison on a shared model is lost.
- Item α for the ordinal items is computed with `none` as missing (agreement
  on direction when an item is present). Presence agreement is reported
  separately and is poor: `journalist` 0.04 / −0.05. Models mostly disagree
  on *whether* the journalist characterises the target at all.
- A missing quote voids its item (like a quote not found) instead of
  invalidating the call. This is our reading of spec § 3.5.

**Deferred on purpose**

- Human labels, still: without them, nothing here measures validity.
- Using `voice` (α ≈ 0.69) or the actors' `position` (90 % against
  Swissvotes) as graph features instead of depiction. That is a new question
  and needs its own spec.

**Commits:** `5de1c0a`, `327fd70`, `c86afb4`, and the closing commit of this entry.

---

## 2026-12-04 — Entities of the 2021 vote articles, linked to Wikidata, with a participant / third-party label per vote

**What we wanted**

The outlet–actor graph needs, for every kept article, who is named and how
often, one node per actor across languages. `docs/ner_spec.md` fixed the
method before any run: the A-631 inline tagging made bilingual, Wikidata
linking in German and French, and per vote a participant / third-party label
(Swissvotes recommendation, or the article's own role call). Scope: the 2021
votes, 3,024 articles (2,074 de, 950 fr), 12.87 M characters.

**How we went about it**

`mediapos.entity_run` reuses `mediapos.ner`, `actors` and `linking` without
touching the A-631 prompts; the French lexicon (titles, articles, ballot
words, stop words) is swapped in for French articles only. Gate on a fixed
slice (seed 0, 100 de + 100 fr, stratified by outlet), against Haiku 5.5:
DeepSeek V4.1 Flash (`1017`, OpenRouter, ZDR endpoints) passes all four
criteria in both languages — well-formed pieces 1.00 / 1.00, characters lost
0.000 / 0.000, entity F1 0.815 / 0.816 (bar 0.80), role κ 0.668 / 0.724 (bar
0.60, on DeepSeek's own entity list). Then the full tagging, linking, one role
call per article, Supabase, checks (`scripts/22_ner.py`, phase by phase).

**The result**

- 49,228 mentions, 5,361 entities, 3,019 with a QID; 80.0 % of German and
  81.1 % of French mentions sit under a QID (persons 73 % / 70 %, organisations
  85 % / 86 %).
- Parties: SVP/UDC, SP/PS, FDP/PLR, Grüne/Verts, GLP/PVL, EVP, EDU, PdA, MCG and
  CVP/PDC land on one QID across languages. Die Mitte does too, but 361 German
  mentions of the bare form "Mitte" stay unlinked.
- 7,784 entity × proposal rows: 2,964 participants, 4,820 third parties. Of the
  recommending organisations mentioned in a proposal's articles, 96.5 % are
  also found participant by the article role.
- Supabase `entities`, `article_entities`, `vote_entities` and the view
  `outlet_entity_vote_month`, read back identical to the local tables;
  `actors.wikidata_qid` filled for 28 of 46 actors.
- Cost $1.38 (DeepSeek $1.04, Haiku reference $0.33), about 1 h 40 of phases.

**Decisions to keep**

- **FDP and SP have no `actors.wikidata_qid`.** The rule fixed before the run
  fills it only when every name search agrees; "Freisinnig-demokratische
  Partei" finds the historical FDP and "Sozialdemokratische Partei" finds the
  German SPD. Their mentions are linked correctly, but their Swissvotes
  recommendations do not reach rule (a), so for 2021 they are participants only
  through the article role. Not patched after the fact: a fix is a new,
  labelled run.
- **A QID found for several actors goes to none** (kvp and cvp both found the
  PDC). Added after the first store, when the collision showed up; recorded in
  the interpretations.
- **Stimmfreigabe does not make a participant**: it states no side.
- **Wikidata needs a contact in the User-Agent.** Without one, Wikimedia counts
  the client as unidentified, 10 requests a minute; the gate stalled on 429s.
  `WIKIDATA_CONTACT` is read from `.env`, never written to a file.
- **Haiku 5.5 takes no temperature** through the API; the reference uses its
  default sampling (thinking disabled, effort low).

**Deferred, on purpose**

- The region diagnostic is only a first number: 89 % of entities (83 % of
  participants) are seen in one language only. That is the confounder the
  project assumes until a diagnostic says otherwise.
- The participant label is generous: one article saying participant is
  enough, and the article role supplies most participants. The share is
  stored so a stricter threshold can be applied later, labelled exploratory.
- No precision or recall: no hand labels, by decision.

**Commits:** `19d3673`, `869baeb`

---

## 2026-12-04 — Vote filter, 2020–2024: no candidate passes the bar; an exploratory run keeps 9,658 articles

**What we wanted**

Step 3 counts, per vote and outlet, the articles whose *main subject* is that
vote. The relevance-method test showed the failure was a missing definition, so
`docs/vote_filter_spec.md` gives the model one: a codebook with five negative
categories (passing, context, roundup, other proposal, page), one call per
(article, voting day), and a bar fixed beforehand on the A-631 test half:
precision ≥ 0.85, recall ≥ 0.85, |count error| ≤ 0.10.

**How we went about it**

Amendments recorded in the spec before any result: script numbers 19/20; the
Swissdox terms of use (2026-07-22, clause 4) forbid sending text to an LLM
without permission, the user confirmed the Anthropic use is known to Swissdox,
so the four OpenRouter candidates were dropped before any call; and, by user
decision before any count, the scope shrank to the votes of **2020–2024**
(15 voting days, 48 proposals, the 15 outlets). Keywords: titles plus variants
proposed once by Opus 5.5 from the titles only, frozen before stage 1 (1,570,
$0.50). Stage 1 (J−56..J+3, whole-word, inflections allowed) gave **17,516**
candidates (10,626 de, 6,890 fr). Budget gate: Haiku 5.5 projected at $6.12
(cut 4,000) and $4.97 (cut 2,000), both kept. Prompt written on the dev half
only, from metrics by tier (no article text read): v0 P 0.832 / R 0.871, v1
0.855 / 0.895, v2 0.876 / 0.865; v2 frozen (largest smallest margin), 2 of 3
revisions used.

**The result**

Negative. On the A-631 test half (237 articles, 172 positive):

| | P | R | count error | strong P / R |
|---|---|---|---|---|
| Haiku 5.5, cut 4,000 | 0.859 | **0.849** | −1.2 % | 0.667 / 0.787 |
| Haiku 5.5, cut 2,000 | 0.889 | **0.837** | −5.8 % | 0.723 / 0.770 |

Both fail recall, the first by one article (146/172). Under the spec there is no
full run and the verdict is "none". At the user's request, an **exploratory**
run, outside the verdict, used the closest candidate (Haiku, 4,000, prompt v2):
all 17,516 candidates labelled in 2 min (107 calls/s, no rate limit, 47 % of
input tokens from cache), **9,658 kept** (6,469 de, 3,189 fr), 6,747 none
(4,299 passing, 1,442 page, 967 context), 1,106 roundups, 44 invalid answers.
On that run, descriptive only:

- V2, Opus 5.5 on 300 stratified candidates: κ (main label) 0.796 overall,
  0.794 de, 0.797 fr; positive agreement 0.861. Disagreement is one-sided:
  Haiku positive / Opus negative 35 times, the reverse 2 times.
- V3, fög Abstimmungsmonitor counts (47 rows, Swissvotes copies of the final
  reports): Spearman ρ = 0.75. Our counts are lower everywhere, as expected
  (roundups excluded, main subject only), and collapse for proposals voted in
  pairs: Mietrecht Eigenbedarf 10 vs 169, Pestizid 92 vs 525, Trinkwasser
  117 vs 559, Renteninitiative 86 vs 295.

The kept articles are in Supabase, without text: `articles` (9,658, with the
quarter file that holds each text) and `article_votes` (article × proposal,
lag in days, label provenance), both read back exactly
(`scripts/21_store_vote_filter.py`).

Cost $6.61 (keywords 0.50, validation 2.68 of 5, full run and probe 3.43 of
25); wall clock 0.84 h of 6. Outputs: `data/out/vote_filter.json`,
`data/out/vote_filter_labels_exploratory.parquet` (no text).

**Decisions to keep**

- **The user accepted the exploratory labels as the vote filter for
  2020–2024**, knowing they miss the recall bar (0.849 < 0.85). The verdict
  is not rewritten: the labels carry no validated precision or recall, and
  the report cannot claim one without a hand-labelled sample.
- Paired proposals are the main weakness of "main subject, roundups excluded":
  twin initiatives covered together lose most of their articles. Any count for
  such a pair must say so, or be reported for the pair.
- Haiku is more inclusive than Opus with the same prompt; if a precision
  sample is drawn, stratify it by the Haiku label.

**Deferred, deliberately**

- A third prompt revision: allowed, but the test half is spent; a new prompt
  would need a new held-out set.
- 2018–2019 and 2025–2026 votes: out of this run's scope.
- A hand-labelled stratified sample (other votes, French): still needed before
  the report claims a precision.

## 2026-12-04 — Every article of the outlet set, 2017-01 → 2026-11, pulled, checked and stored

**What we wanted**

A per-outlet article count around any vote, over any horizon, with its
denominator. Until now the corpus was 19 event windows of 44 days: nothing
before or after them, and no way to tell an outlet that wrote little from an
archive with a hole.

**How we went about it**

A spec first (`docs/continuous_pull_spec.md`), with the coverage thresholds
fixed before any count was read. Then one unfiltered query per calendar
quarter for the 23 codes of `outlets.csv` (core, reserves, Der Bund): 40
queries, all validated with `test=1` on the first pass. The pull started one
quarter at a time and was switched mid-run to 4 compiles in flight; the
quarters already done were skipped by their sha256. Each archive was measured,
converted to zstd Parquet in 10k-row chunks, checked, uploaded to a private
bucket, downloaded back and hashed, and its counts written to two tables.

**The result**

- *Amended the same day:* `PULL_UNTIL` moved to 2026-12-02 so the window of
  the last voting day (2026-11-29, J+3) is whole; 2026Q4 was pulled again
  (+1,730 articles for Dec 1–2, Oct–Nov identical), now 3,731,269 articles.
- 3,729,539 articles, 4.08 GB of `.tsv.xz`, 5.0 GB of Parquet, every quarter
  far below the 1 M cap (max 134,271). The spec's estimate (3.75 M) held.
- Hard checks pass: 23 known codes; 40 contiguous quarters; no truncation;
  archive sha256 = receipt; Parquet rows = archive rows = receipt in 40/40;
  0 rows outside their quarter; 41/41 Storage objects identical after the
  round trip. `corpus_pulls` holds 40 rows, `outlet_month_counts` 2,737
  (23 codes × 119 months, empty months written as 0).
- Coverage (§ 8): all 15 outlets, the 4 reserves and Der Bund pass, with no
  thin and no empty month. `docs/outlets.md` is final for 2017–2026.
- Reproducibility against the September pulls: 396 of 399 code × window
  counts are identical. **Flagged:** on 2023-02-17 → 2023-04-02, NZZ went
  from 1,606 to 1,988 (+24 %) and NZZ am Sonntag from 408 to 624 (+53 %).
  Swissdox has added articles to that period since September; the old A-631
  work is not affected (other window), but any count on that window from the
  old pull is now stale.

**Decisions to keep**

- **Dates are local, not UTC.** Swissdox filters on the local date of
  `pubtime` (`+01`/`+02`); in UTC an article at 00:31 on 1 January lands on 31
  December. Months, quarter bounds and `outlet_month_counts` use the local
  date; the Parquet stores `pubtime` in UTC, so any later date window must
  convert to Europe/Zurich first.
- **Nothing is de-duplicated.** Repeated ids and print/online overlap are
  measured, not dropped. The 20 Minuten print and online codes coexist for
  108 months and share only ~2.6 % of their headlines within a week, so
  "print until the splice" leaves out most of their online output; that
  choice is the vote filter's, not this pull's.
- **Uploads go over plain HTTP/1.1.** The supabase client forces HTTP/2 and
  sent a 140 MB file at ~1 Mbit/s with a core saturated; streaming with
  `requests` went at ~145 Mbit/s. The trap will bite any other large upload.
- **4 compiles in flight, submits 20 s apart**: enough to cut the pull to
  ~1 h 15 on a shared academic service, without the bursts that make the API
  return false 500s. Two quarters (2018Q3, 2018Q4) sat ~40 min in the server
  queue while later ones finished; the bound is what kept them from blocking.

**Deferred, on purpose**

- 2008–2016: out of scope until the method works on this slice.
- The relevance filter and the `articles` / `article_votes` tables: they
  depend on the vote-filter spec.

**Commits:** `67a90ba`, `ce7557f`, `7484b6a`, `0d05cee`, `f4c110e`, `c310105`, `c367e3c`, `4cba6b3`, `5f9235e`, `c426ed2`, `826abb7`
## 2026-12-04 — Relevance-method test on A-631: no method is sufficient for counting vote coverage per outlet

**What we wanted**

Step 3 counts, per vote and outlet, the articles *about* the vote. The regex
also catches passing mentions (1,086 hits on A-631 DE, 343 kept after review).
Before running anything over 168 votes, we tested which method is cheap and
still good enough, against the hand review, with the bar and the verdict rule
fixed beforehand in `docs/relevance_method_test_spec.md`.

**How we went about it**

`scripts/16_relevance_method_test.py` fetches the staged inputs from the private
bucket (sha256 checked), runs M0 (old Haiku label), M1 (keyword rule), M2
(bge-m3 cosine to a fixed reference, threshold by 5-fold CV, out-of-fold only)
and M3 (Haiku 5.5 on the full body), and computes every metric of the spec with
seed 0. Choices the spec left open (week in Europe/Zurich, tie-breaking of the
M2 threshold, "closest" method) were fixed in the script before the first run
and are listed in the JSON. M0–M2 ran first in a cloud session without an
Anthropic key; M3 ran the next day on a local machine. M2 reproduced there:
same labels on all 1,086 articles, max score difference 1.2e-6.

**The result**

Negative. On the full gold set (473 articles, 343 positive):

| | P | R | count error | outlets > ±25 % | strong P / R |
|---|---|---|---|---|---|
| M0 | 0.725 | 1.000 | +37.9 % | 10 of 14 | 0.482 / 1.000 |
| M1 | 0.812 | 0.854 | +5.2 % | BU +40 %, NZZ −32 % | 0.572 / 0.752 |
| M2 | 0.749 | 0.930 | +24.2 % | 5 of 14 | 0.500 / 0.884 |
| M3 | 0.787 | 0.980 | +24.5 % | 5 of 14 | 0.569 / 0.992 |

Verdict: none sufficient; closest M1, failing precision and the per-outlet
criterion. M1 gets the overall count right only because its errors cancel —
BU over-counted, NZZ under-counted — which is exactly the outlet-dependent
error the bar is there to catch. Reading the whole body did not fix M0: M3
keeps nearly every positive but also 61–83 % of each negative tier (framework,
passing, roundup, page), so it over-counts as much as embeddings do. M2 ranks
poorly (AUC 0.767, 0.679 on the strong subset). Every number reproduces from
`data/out/relevance_method_test_labels.parquet` (P, R and count errors
recomputed independently). M3 cost $1.03, about twice the pre-run estimate.

**Decisions to keep**

The 4,000-character cut was not M0's main flaw: with the full body, Haiku
still disagrees with the reviewer on what "main subject" means. The strong
subset matters: every method loses most of its precision without the
headline-only positives. The gold set is conditioned on the old Haiku label,
so recall among the 613 unreviewed articles stays unmeasured.

**Deferred, on purpose**

No exploratory variant (another prompt, a tighter M2 threshold, M1 with other
k) was tried: anything tuned after reading these results could not enter the
verdict. Step 3 needs a decision on what to count instead, and the step 3
precision for the report still comes from a stratified hand-labelled sample.

**Commits:** `fd40a1f`, `79c0515`, `be1de78`

---

## 2026-12-03 — Inventaire des votations fédérales 2000–2026, avec les mots d'ordre comme vérité terrain

**Ce qu'on voulait**

Un inventaire complet et rejouable de toutes les votations fédérales depuis
2000 — résultats nationaux et cantonaux, et mots d'ordre des partis et
associations — pour ancrer le plan centré sur les votations et valider les
axes latents.

**Comment on a procédé**

Un repérage des sources d'abord (`docs/vote_inventory_sources.md`) : JSON OGD
de l'OFS pour le calendrier et les résultats, Swissvotes pour les mots
d'ordre, le tableau OFS T 17.03.01.04 en contrôle croisé. Puis un script
(`scripts/14_vote_inventory.py`) qui télécharge, vérifie par assertions dures,
normalise en quatre tables et téléverse, avec un manifeste versionné. Le
premier passage a échoué sur trois contrôles ; on a tranché chacun
explicitement plutôt que d'assouplir en silence.

**Le résultat**

243 objets sur 85 dimanches (2000-03-12 → 2026-11-29), tous les contrôles
passent. Dans Supabase : `votes` (243), `actors` (46), `vote_results`
(6 561 = 243 × 27), `party_recommendations` (9 569), plus les 88 fichiers
bruts dans un bucket privé. Hash et nombre de lignes identiques à la
relecture ; la clé publique est refusée sur les tables.

**Décisions à retenir**

- Les résultats viennent de l'OFS seul. Swissvotes n'a plus de décomptes
  nationaux depuis 2024-06-09, et 9 objets plus anciens diffèrent de 1 à 200
  voix (562 et 665 non tranchés) ; ces écarts sont figés, un nouveau fait
  échouer le script.
- 1 035 cellules vides chez Swissvotes, non définies par le codebook :
  stockées `unknown` avec `raw_code = ''`, distinctes de `.`.
- Accord Swissvotes/OFS : 2 700 sur 2 839 cellules, avec une traduction
  documentée. Le chiffre du repérage (2 688/2 799) n'était pas rejouable.
  Piège : Swissvotes cite l'OFS parmi ses sources, donc cet accord montre un
  codage cohérent, pas une confirmation indépendante.
- `VOTES_UNTIL` est une constante, pas « aujourd'hui » : une votation
  postérieure ne change aucun compte.
- Les QID Wikidata des acteurs restent vides ; le liage d'entités les
  remplira.

**Différé, volontairement**

- La visualisation (sous-étape 3) : abandonnée.
- Les élections fédérales : un calendrier séparé, nécessaire avant de fixer
  la fenêtre d'étude et pour la VARX, pas encore construit.
- Les migrations ne passent pas depuis une session cloud (pas de connexion
  Postgres directe) : à appliquer en local.

**Commits :** `46bb89c`, `69d29a4`, `8872b71`, `3c2b983`, `03ec820`

---

## 2026-12-02 — Le ton par trois LLM sur A-631 : mesuré de bout en bout, et il ne passe pas ses barres

**Ce qu'on voulait**
Savoir comment chaque média dépeint chaque acteur, à partir de l'article entier et
pas d'une fenêtre de ±1 phrase (la fenêtre lisait l'opinion d'un acteur comme son
image). Trois modèles de trois labos, avec et sans masquage du nom, sur A-631 DE,
selon `docs/tone_llm_spec.md`, et des barres fixées avant de voir un seul chiffre.

**Comment on a procédé**
Entrées tirées du bucket Supabase et revérifiées (hashes, 343 / 9 139 / 621
lignes, tous les spans). Le scoreur écrit chaque appel dans `tone_calls`, valide
ou non, et reprend là où il s'est arrêté. Pilote de 30 paires stratifiées × 6
appels, jugé par une porte automatique (invalides ≤ 10 %, citations valides ≥ 90 %,
`n/a` ≤ 60 %) : les trois modèles passent. Codebook gelé en 1.0. Puis 18 462 appels,
300 réplicats, les diagnostics du § 5, les camps (Swissvotes, P102, 6 lignes à la
main), la page locale et les figures. Session distante, sans l'utilisateur.

**Le résultat**
18 462 lignes en réplicat 0 (3 077 par modèle et condition), 300 en réplicat 1,
aucune erreur d'API, aucun jeton de raisonnement facturé, 8,16 $ au total.
Résultat négatif, contre les barres écrites d'avance :
- accord entre modèles, α ordinal non masqué = **0,550** [0,526 ; 0,573] : **échoue**
  (barre 0,667). Masqué 0,561. Par paire : 0,606 / 0,539 / 0,534.
- effet du nom, β(masqué) = **−0,079** [−0,106 ; −0,053] : |β| < 0,10 tient, mais
  l'IC exclut 0 : **échoue**. Le nom bouge la médiane dans 37,4 % des paires.
- par camp, l'effet a un signe : nommer un acteur du oui le rend plus négatif
  (−0,08), un acteur du non plus positif (+0,18). Les modèles apportent un a priori
  sur les noms, malgré la règle 9 du codebook.
- stabilité : α test-retest 0,92 / 0,82 / 0,80, aucun modèle signalé. Les modèles
  sont stables chacun de leur côté ; c'est entre eux qu'ils divergent.
- santé : invalides 0,10 % / 2,31 % / 0,18 %, aucun modèle exclu. Fuite après
  masquage dans 1,75 % des lignes ; sans elles, β ne change presque pas.
**Le ton ne pondère pas le graphe.** Les visualisations existent, marquées
exploratoires, dont un onglet par média qui place chaque entité sur un axe de
−2 à +2, colorée par camp. Migration v2 appliquée ensuite en local : la vue SQL
`tone_pairs` retombe exactement sur l'agrégation Python (3 077 / 2 915 / 2 841
paires, delta moyen 0,0794), et les diagnostics recalculés en local sont
identiques au chiffre près.

**Décisions à retenir**
- Pas d'annotateurs humains, et le codebook a été gelé **sans lecture humaine du
  pilote** : la porte ne mesure que la mécanique. Trois modèles d'accord peuvent
  partager un biais ; ici ils ne sont même pas d'accord.
- La ligne de version est hors du texte haché : geler n'a pas changé
  `codebook_sha`, donc les 186 lignes du pilote et du test sont reprises dans le
  run complet. Mêmes octets envoyés, donc légitime.
- Les traits d'union conditionnels (U+00AD, 14 articles) sont ignorés dans la
  vérification des citations, comme les espaces ; `--revalidate` a réappliqué la
  règle aux lignes du pilote (4 changées). Les guillemets que Mistral ajoute
  autour d'une citation ne sont pas retirés : verbatim veut dire verbatim.
- La migration v2 n'a pas pu être appliquée dans la session distante (pas de
  connexion Postgres) : les champs v2 ont d'abord vécu dans `raw._v2`, puis
  `13_backfill_v2_columns.py` les a copiés. Depuis WSL, l'hôte direct de
  Supabase est IPv6 seul : passer par `--pooler aws-1-eu-west-1.pooler.supabase.com`.
  Et Supabase coupe une connexion HTTP/2 après ~10 000 requêtes : tout appel
  en boucle doit être réessayé.
- La régression du nom n'utilise que les paires avec une médiane dans les deux
  conditions, sinon une paire qui devient `n/a` déplace la pente par composition.
- Code 3 de Swissvotes = « pas de parole », pas « liberté de vote » (c'est 5) :
  les deux vont en `neutral`. 480 entités sur 621 restent sans camp.

**Différé, volontairement**
Les 23 réponses de Mistral tronquées à 400 jetons restent invalides (le
paramètre est fixé par la spec). L'Aargauischer Gewerbeverband lié au
Gewerbeverband national est une erreur de liage en amont, pas corrigée ici.
Le pilote reste à lire à la main, localement.

**Commits :** `c814e0a`, `0aad858`, `56adfcd`, `b8ec498`, `f0110ae`, `92a4fd1`, `21c88bb`, `1217009`, `422518d`, `b5e537b`

---

## 2026-11-04 — Des articles d'une votation aux comptes par entité Wikidata

**Ce qu'on voulait**
Le graphe média–acteur exige de savoir, article par article, qui est nommé et
combien de fois, avec *SVP* et *Schweizerische Volkspartei* sur un seul nœud. On
n'avait que des archives brutes. On a prototypé sur une tranche : DE seul, une
votation (A-631, Begrenzungsinitiative).

**Comment on a procédé**
Filtre regex sur le nom de l'initiative (1 086 articles), balisage vers texte,
label de pertinence par Haiku (473). spaCy, GLiNER et Haiku comparés sur les mêmes
articles ; seul Haiku continue, avec un balisage en ligne réaligné sur l'original.
Puis normalisation entre articles, résolution des noms vagues article par article,
liaison Wikidata (règle, puis Haiku, puis seconde recherche sous le nom officiel)
et fusion par QID. Une revue à la main a ensuite retiré 130 articles. Enfin le
calcul est passé du notebook 02 aux modules `preprocess`, `relevance`, `ner`,
`actors` et `linking`, avec les premiers tests du paquet.

**Le résultat**
343 articles, 9 139 mentions, 621 entités, 92,1 % des mentions sous un QID.
`entity_per_article` donne le compte par article, et un assert vérifie que les
sommes retombent sur les totaux. Les 9 partis de référence et Kurt Fluri sont
trouvés avec le bon QID ; Fässler et Piller Carrard sont à 0, ce qui est juste
pour ces articles. Après le passage en modules, les deux tables sont identiques à
une référence sauvée avant, sans aucun nouvel appel, et 35 tests passent.

**Décisions à retenir**
- Demander à Haiku une liste de noms puis la chercher dans le texte ne marche pas :
  toute graphie absente de la liste était perdue, surtout les noms de famille seuls.
  Remplacé par le balisage en ligne, à ne pas retenter.
- Le label de Haiku ne suffit pas. Il ne lit que le début de l'article, et les deux
  plus gros articles « related » étaient des tickers locaux, soit 8,4 % des
  mentions balisées. D'où `data/review/a631_relevance_review.csv`.
- Cette revue déplace la visibilité, et pas uniformément : SVP −19 %, FDP −41 %,
  CVP −49 %, SP −66 %. Retirer les articles sur l'accord-cadre (rang 4) est un
  jugement, et il pèse surtout sur le CVP. La méthode doit le dire.
- Une classe Wikidata (P279) n'est jamais un acteur, sinon *Stadtrat* fusionne les
  conseils de plusieurs villes. Un lieu sans siège n'est pas une organisation,
  sinon les Verts deviennent le hameau de Grünen.
- Pas de `maxlag` sur des lectures, et une réponse d'erreur n'est jamais mise en
  cache : 326 erreurs *too busy* passaient pour des recherches vides.
- Les prompts restent octet pour octet : ils font partie des clés de cache Haiku.

**Différé, volontairement**
Aucune mesure de précision : la vérification à la main du top 200 a été
abandonnée, et 222 articles ont été gardés sur leur seul titre. Les copies d'un
même texte entre médias comptent encore séparément. Ce code reste exploratoire,
limité à A-631, sans seed ni manifeste : rien n'en sort pour le rapport tel quel.
Le ton ciblé vient ensuite, sur une autre branche.

**Commits :** `8bac5c9`, `19bebd6`, `292f7ff`, `9d8a9dd`, `b6289bb`, `0394fb7`, `8442781`, `ca93b97`, `cb04cc6`

---

## 2026-09-14 — Le répertoire d'événements d'amorçage : 20 événements suisses, reproductibles, avec leurs acteurs en QID

**Ce qu'on voulait**
Un banc d'essai pour le liage d'entités interlingue, et un agenda contrôlé pour
comparer les médias entre eux. Sans ça, on ne peut ni mesurer si UDC et SVP
fusionnent correctement en un nœud, ni savoir si une différence entre deux
titres vient du média ou simplement du fait qu'ils ne couvraient pas la même
chose ce jour-là. La contrainte : aucune ligne écrite de mémoire, et un script
qui, relancé, retombe sur exactement le même jeu.

**Comment on a procédé**
Reconnaissance d'abord — quatre agents en parallèle, un par source, avec pour
seule mission de vérifier l'accès réel : format, endpoint, champs, volume.
Ensuite l'implémentation en séquentiel, prototype sur une seule votation avant
toute généralisation.

Swissvotes donne le bloc A. Les deux axes se calculent depuis le fichier :
polarisation depuis le partage de l'électorat entre les partis du oui et du non,
Röstigraben depuis l'écart de taux de oui entre cantons romands et alémaniques.
Wikidata fournit les blocs B, C et E, classés par nombre de versions
linguistiques Wikipédia. Curia Vista relie chaque objet de votation à des
personnes nommées, et `P1307` les transforme en QID sans jamais comparer une
chaîne de caractères.

**Le résultat**
20 événements — 8 votations, 4 élections du Conseil fédéral, 3 événements
suisses hors calendrier institutionnel, 1 contrôle consensuel, 4 internationaux
en diagnostic. 304 lignes d'entités sur 65 QID distincts, deux lignes par acteur
(une par langue), donc déjà la liste d'arêtes qu'attendra le graphe biparti.
20 requêtes Swissdox construites et validées contre l'API vivante, aucun article
téléchargé.

Deux runs consécutifs produisent des CSV identiques au byte près. C'était le
contrat ; il tient.

**Décisions à retenir**
L'exclusion des médias est passée d'un objet nommé à la main au **code de
domaine `12.5`**. Nommer le paquet d'aide aux médias ratait No-Billag, qui porte
le même code : les médias y sont partie prenante autant. Une règle mécanique a
attrapé ce qu'une liste manuelle manquait.

Le trou cantonal 2024 de Swissvotes a été rebouché (8 objets via les classeurs
OFS par objet, 2 via l'open data OFS). Ce n'était pas cosmétique : le vivier
passe de 46 à 56 objets, les médianes bougent, **et le bloc A change**. Sans ça
le jeu s'arrêtait de fait en mars 2024 sans que rien ne le dise.

La **porte temporelle** sur les partis règle d'un seul mécanisme ce qui aurait
été deux cas particuliers : la fusion PDC+PBD du 2021-01-01 et le renommage du
PLR de 2009. Wikidata n'a aucune conscience du temps — chercher « CVP »
aujourd'hui retourne un parti dissous, sans avertissement. La porte est à nous.

« Événements dominés par des acteurs étrangers » s'opérationnalise par `P710` :
le sommet Biden–Poutine de Genève sort, le rachat de Credit Suisse par UBS
reste. Le critère était dans la consigne ; il fallait le rendre calculable.

**Le piège à ne pas oublier**
Le 100 % de réconciliation est le **plafond d'une jointure par identifiant**, pas
une preuve que le liage fonctionne. Aucune ligne ne vient d'une forme de surface
trouvée dans du texte — c'est voulu, un corrigé construit par appariement flou
ne vaut rien. Le vrai test arrive avec les articles.

Trois événements ne portent **aucun** acteur de référence : Wikidata n'en nomme
pas. Ils gardent leur usage en comparaison à agenda contrôlé, ils perdent leur
usage comme cas de test. C'est signalé dans la table, pas rafistolé.

Et le constat structurel de la reconnaissance, qui dépasse ce lot : le côté
francophone de Swissdox n'est pas un espace médiatique francophone, c'est un
groupe de presse (TX Group) plus Le Temps et rts.ch. Le Nouvelliste, La Liberté,
ArcInfo, Le Courrier, Le Quotidien Jurassien sont absents du corpus, et il n'y a
aucune agence de presse. **Langue et propriétaire sont colinéaires par
construction** — à écrire dans le rapport comme une limite du corpus, pas à
découvrir dans six semaines comme un diagnostic.

**Le corpus, tiré ensuite**
Le volume ne pouvait pas se connaître avant de tirer : `estimateResults`
annonçait 574 pour une fenêtre qui en a rendu 87 403. Donc un pull d'étalonnage
d'abord, puis les autres. Total : **1 650 143 articles, 1,93 Go** sur 19
fenêtres — 19 et non 20, parce que deux objets votés le même jour partagent une
fenêtre, et les compter deux fois présenterait les mêmes articles comme deux
observations indépendantes.

Le tirage est **sans filtre de mots-clés**, volontairement. Sur la fenêtre
d'étalonnage, 1,7 % des articles mentionnent l'objet de la votation. Les 98 %
restants ne sont pas du déchet : ce sont le **dénominateur**. La visibilité est
une part d'attention, et une part sans dénominateur n'est qu'un décompte.

**Différé, volontairement**
La déduplication des quasi-doublons, et le liage d'entités sur texte réel. Le
notebook `notebooks/01_explore_the_data.ipynb` montre pourquoi les deux sont
indispensables : un scan regex naïf sur une fenêtre place les 16 titres
alémaniques en tête, le premier romand 17ᵉ. Soit la presse alémanique parle
vraiment plus des partis fédéraux, soit nos formes de surface allemandes
matchent mieux que les françaises. On ne peut pas trancher depuis ce graphique —
c'est précisément ce que le bloc E existe pour tester.

**Commits :** `1c64fbb`, `73167f6`, `ca54c3e`, `ef5f4ac`, `d9d2bbb`, `5a92f3c`, `bf69836`, `73dc55f`, `485a657`
