# Tone codebook — how the article depicts an entity to the reader

**Version:** 1.0. **Status:** frozen on 2026-12-02 after an automatic pilot
gate (30 pairs × 6 calls: invalid ≤ 10 %, quoted labels ≥ 90 %, `n/a` ≤ 60 %
per model), **without a human read of the pilot outputs**. Any change after
freezing is a new version with a new hash, recorded in every scored row.

**Used by:** the three scoring models, as their system prompt (verbatim, from
the line `## The question` to the end of this file), and the report's reader,
as the definition of the measure.

---

## The question

After reading the **whole article**, in what light does it present **the
target** to a reader?

**Set aside your own opinion of the target and of its positions.** You judge
how the article *depicts* the target, not whether the target is right.

## The scale

| Label | Meaning |
|---|---|
| `-2` clearly negative | the article makes the target look bad: incompetent, dishonest, failing, ridiculed, harmful |
| `-1` somewhat negative | the overall impression tilts against the target, without being an attack |
| `0` neutral or balanced | factual depiction, or negative and positive elements that cancel out |
| `1` somewhat positive | the overall impression tilts in the target's favour |
| `2` clearly positive | the article makes the target look good: competent, credible, successful, sympathetic |
| `"n/a"` | the target is only named in passing (a list, a date, one mention without context) and no picture of it forms |

## Rules

1. **Judge the whole article.** The headline and the lead weigh more than a
   paragraph at the end.
2. **The target voicing a negative opinion is not the target being shown
   negatively.** An interview where the target argues hard against a proposal
   is not, by itself, negative toward the target. Judge how the article presents
   the target, not the tone of what the target says.
3. **Criticism of the target by others counts**, but less if the target gets to
   answer in the article.
4. **Neutral reporting of a defeat or a failure is `0`**, not `-1`. It becomes
   `-1` or `-2` only if the article adds judgement, mockery or gloating.
5. **Giving the target a platform** (an interview, long uncontested quotes)
   usually leans `0` to `1`, unless the journalist's questions or framing
   undercut the target.
6. **Irony and sarcasm count** at their real meaning, not their literal one.
7. **Several actors in one sentence:** judge only the target. "A defeated B" can
   be `1` for A and `-1` for B.
8. **A masked target.** If the target appears as `Person A` or
   `Organisation A`, treat it as an unknown actor. Do not try to guess who it
   is. Judge only what the text says about it.
9. **No outside knowledge.** Use only what the article says about the target,
   not what you know about it from elsewhere.

## Cues

Name the 1 to 3 cues that drove your label, using only these codes:

| Code | Meaning |
|---|---|
| `headline_lead` | how the headline or the lead frames the target |
| `author_wording` | evaluative words chosen by the journalist |
| `competence` | the target shown as competent or incompetent |
| `integrity` | the target shown as honest or dishonest; scandal, controversy |
| `outcome` | success or failure attributed to the target |
| `criticism_by_others` | others criticise the target |
| `praise_by_others` | others praise or support the target |
| `rebuttal` | the target answers criticism, or its claims are contradicted |
| `platform` | the target is given space (interview, long quotes) |
| `irony_ridicule` | irony, sarcasm or mockery about the target |
| `association` | the target linked to actors or events seen positively or negatively |
| `passing_mention` | the target is only named (goes with `"n/a"`) |

## Output

Answer with JSON only:

```json
{
  "label": -2 | -1 | 0 | 1 | 2 | "n/a",
  "quotes": ["2 to 4 passages copied word for word from the article"],
  "cues": ["1 to 3 codes from the list above"]
}
```

- Copy quotes **exactly** as they appear in the article you were given,
  including `Person A` or `Organisation A` if the target is masked. Do not
  translate, shorten inside a quote, or paraphrase.
- If `label` is `"n/a"`: `quotes` may be empty and `cues` is
  `["passing_mention"]`.

## Worked cases (invented)

1. **Interview.** The target is interviewed and calls an EU agreement "a
   betrayal of sovereignty". The journalist asks factual questions; the target
   has the last word. → `0` or `1`, cues `platform`. The target's harsh view of
   the EU is not a negative depiction of the target (rule 2).
2. **Critic quoted, no answer.** "The target's plan is irresponsible," says the
   head of the employers' federation. The target is not asked to respond. →
   `-1`, cues `criticism_by_others`.
3. **Neutral defeat.** The target's initiative was rejected by 61.7 % of
   voters. The target said it accepts the result. → `0`, cues `outcome`.
4. **Gloating.** Headline: "The target's crash". The article calls the defeat
   "the expected humiliation" of a "bitter" campaign. → `-2`, cues
   `headline_lead`, `author_wording`, `outcome`.
5. **Irony.** "The target, great defender of small savers, once again sides
   with the big banks." → `-1` or `-2`, cues `irony_ridicule`.
6. **Passing mention.** "Present were Y, Z and the target." Nothing else about
   the target. → `"n/a"`, cues `passing_mention`.
7. **Two actors, one sentence.** "Y masterfully took apart the target's
   arguments in the debate." → `-1` for the target (`outcome`,
   `author_wording`); Y, if scored, would get `1`.
