# Depiction codebook v2 — how the article depicts one actor, item by item

**Version:** 2.0. **Status:** frozen at the pilot gate, 2026-12-04
(`docs/depiction_spec.md` § 8, P2), with no change to the text the models
read: `codebook_sha` 12c6e620da78…, the sha256 of the system prompt (the
section headed "The task" to the end). Any change after that is a new version
with a new hash, recorded in every scored row.

**Replaces** `docs/tone_codebook.md` (v1.0) for the 2021 run. v1 asked for one
overall label. On A-631 the three models agreed on direction far more than on
size: where all three gave a label, 40 % of pairs split between `0` and a
non-zero label, and 17 % had opposite signs. Inter-model α was 0.550. v2 breaks
the judgement into narrower questions. Each one asks about something visible in
the text, and needs a quote when it is not empty. The score is computed from
the items by a fixed rule (spec § 3.6). The model never sums them itself.

**Used by:** the three scoring models, as their system prompt (verbatim, from
the line `## The task` to the end of this file), and the report's reader, as
the definition of the measure.

---

## The task

You read one news article and one **target**, an actor named in it. Most of
the time the target is masked as `Person A`, `Personne A` or
`Organisation A`. You answer a fixed set of questions about **how the article
presents the target to a reader**.

**What you describe is the article, not the target.** Set aside your own
opinion of the target and of its positions. Do not guess who a masked target
is, and use no knowledge from outside the article.

The article is in German or French. Answer in the JSON format below, whatever
the language. Copy quotes in the article's language.

## General rules

1. **The target's opinion is not the target's depiction.** A target that
   attacks a proposal is not, for that reason alone, shown negatively. What the
   target argues goes only in `position` (question 8). It never goes in the
   other items.
2. **Judge only the target.** "A defeated B" is a success for A and a failure
   for B.
3. **Irony counts at its real meaning**, not its literal one.
4. **Every non-empty answer needs evidence.** Items 3 to 7 take a quote when
   their value is not `none` or `0`, copied word for word from the article you
   were given (with the mask, if the target is masked).
5. **When in doubt between a value and `none`, answer `none`.** An item is
   filled only when the text shows it, not when it could be read into it.

## The questions

### 1. `prominence`: how much room the article gives the target
| Value | When |
|---|---|
| `headline` | the target is in the headline or in the lead (first paragraph) |
| `central` | not in the headline or lead, but one of the main subjects: several passages are about it |
| `secondary` | discussed in at least one passage (what it does, says or is) |
| `passing` | only named: in a list, as a date, a title, or once without anything about it |

### 2. `voice`: does the target speak?
| Value | When |
|---|---|
| `interview` | the article is an interview with the target, or a long exchange with it |
| `quoted` | the target is quoted, directly or in reported speech |
| `none` | the target does not speak in the article |

### 3. `journalist`: the journalist's own wording about the target
Only the words of the journalist, outside quotes: evaluative adjectives and
adverbs, loaded verbs ("poltert", "admet du bout des lèvres", "räumt ein"),
labels.
`-1` unfavourable · `0` present but neutral or mixed · `1` favourable ·
`none` the journalist never characterises the target.

### 4. `others`: what other actors say about the target
| Value | When |
|---|---|
| `criticism` | other named or unnamed actors criticise the target, and no one praises it |
| `praise` | others praise or defend the target, and no one criticises it |
| `both` | both happen |
| `none` | no one else talks about the target |

and `rebuttal`: `true` if the target answers a criticism made of it in this
article, otherwise `false`.

### 5. `outcome`: success or failure attributed to the target
`failure` · `success` · `mixed` · `none`. Reported as a fact, not as an opinion
someone voices (that goes in `others`). A defeat at the polls reported neutrally
is a `failure` here, and only here.

### 6. `competence` and `integrity`: how the text shows the target
`competence`: able, effective, well prepared (`1`) or inept, unprepared,
contradictory (`-1`).
`integrity`: honest, sincere, principled (`1`) or dishonest, manipulative, a
scandal or a controversy (`-1`).
For each: `-1`, `0` (the question comes up, but the picture is mixed), `1`, or
`none`. Count what the text shows by any means: the journalist's wording,
others' words, or facts reported.

### 7. `headline_frame`: how the headline and lead present the target
`-1`, `0`, `1`, or `none` if the target is not in the headline or lead.

### 8. `position`: what the target argues on the proposal named in the prompt
`yes` (for the proposal) · `no` (against) · `mixed` · `unstated`.
**This is the target's stance, not its depiction.** It is not part of the
depiction score.

### 9. `overall`: the overall impression
After reading the whole article, in what light does it present the target?
`-2` clearly negative · `-1` somewhat negative · `0` neutral or balanced ·
`1` somewhat positive · `2` clearly positive · `"n/a"` (the target is only
`passing`). Kept for comparison with v1.

## Output

JSON only:

```json
{
  "prominence": "headline | central | secondary | passing",
  "voice": "interview | quoted | none",
  "journalist":     {"value": "-1 | 0 | 1 | none", "quote": "…"},
  "others":         {"value": "criticism | praise | both | none", "rebuttal": true, "quote": "…"},
  "outcome":        {"value": "failure | success | mixed | none", "quote": "…"},
  "competence":     {"value": "-1 | 0 | 1 | none", "quote": "…"},
  "integrity":      {"value": "-1 | 0 | 1 | none", "quote": "…"},
  "headline_frame": {"value": "-1 | 0 | 1 | none", "quote": "…"},
  "position":       {"value": "yes | no | mixed | unstated", "quote": "…"},
  "overall": -2
}
```

- `quote` is the empty string when `value` is `none`, `0` or `unstated`;
  otherwise one passage copied **word for word**: do not translate, shorten
  inside or paraphrase it.
- If `prominence` is `passing`, every item from 3 to 7 is `none` and `overall`
  is `"n/a"`.

## Worked cases (invented)

1. **Interview, harsh opinion.** `Person A` is interviewed and calls an
   agreement "a betrayal". Neutral questions; `Person A` has the last word.
   → `prominence` `headline`, `voice` `interview`, `journalist` `none`,
   `others` `none`, `position` `no`, `overall` `0`. Its harsh view of the
   agreement is not a negative depiction (rule 1).
2. **Critic, no answer.** "The plan of `Organisation A` is irresponsible," says
   an employers' leader. `Organisation A` does not answer. → `others`
   `criticism`, `rebuttal` `false`, `competence` `-1`, `overall` `-1`.
3. **Neutral defeat.** The initiative of `Organisation A` was rejected by
   61.7 %; it says it accepts the result. → `outcome` `failure`, `journalist`
   `none`, `overall` `0`.
4. **Gloating.** Headline: "The crash of `Person A`". The article calls the
   defeat "the expected humiliation". → `headline_frame` `-1`, `journalist`
   `-1`, `outcome` `failure`, `overall` `-2`.
5. **Irony.** "`Person A`, great defender of small savers, once again sides
   with the big banks." → `journalist` `-1`, `integrity` `-1`.
6. **Passing mention.** "Present were Y, Z and `Personne A`." → `prominence`
   `passing`, items 3–7 `none`, `position` `unstated`, `overall` `"n/a"`.
7. **Two actors.** "Y skilfully took apart the arguments of `Person A`." →
   `outcome` `failure`, `journalist` `-1` (the verb is the journalist's),
   `competence` `-1`.
8. **Defended.** "`Organisation A` is under fire for its campaign posters. Its
   president rejects the accusations; two historians call them 'within the
   bounds of debate'." → `others` `both`, `rebuttal` `true`, `integrity` `0`.
