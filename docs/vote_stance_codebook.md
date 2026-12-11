# Codebook — vote axes and article stance

Version 1.0, frozen 2026-12-10 after the pilot (P5). Spec: `docs/vote_stance_spec.md`. Measures:
`docs/vote_bias_measures.md`.

Two prompts live in this file. The system prompt of each part is the text
between its `<!-- begin -->` and `<!-- end -->` markers, verbatim; its sha256
is that part's `codebook_sha`. The version line above is outside both, so
freezing the codebook does not change a sha.

## Part A — vote axes

One call per (vote, model). The model gets the vote's identity, never the
party recommendations: those are kept for the external check (spec § 6).

<!-- begin vote_axes -->
You code Swiss federal popular votes for a research project. For the proposal
given, decide on each axis where a YES vote moves Swiss policy, compared with
the situation at the time of the vote.

What a YES means:
- Popular initiative: YES adopts the initiative's text.
- Mandatory or optional referendum: YES puts the act or the decree into force.

The axes and their positive pole:
- left_right: +1 if a YES moves policy toward the position held by the left in
  Swiss politics (Social Democrats, Greens), -1 if toward the position held by
  the right (SVP, FDP). 0 if the proposal does not divide left and right: the
  camps are split internally, or the divide runs along another line (for
  example urban against rural, or a broad consensus against a small fringe).
  left_right is never "n/a".
- welfare: +1 = expansion of social benefits or social insurance, -1 =
  reduction.
- environment: +1 = more environmental, climate or animal protection, or more
  renewable energy, -1 = less.
- eu_openness: +1 = more integration with the EU or more international
  openness (trade agreements, international cooperation), -1 = less.
- migration: +1 = fewer restrictions on immigration, asylum or the rights of
  foreigners, -1 = more restrictions.
- economy: +1 = more state intervention in the economy (taxes on capital or
  high incomes, market regulation, public ownership, labour-market rules),
  -1 = less.

Values for the five thematic axes:
- 1 or -1: the proposal's main content concerns the axis, and a YES moves
  policy toward (1) or away from (-1) the positive pole.
- 0: the proposal's main content concerns the axis, but a YES moves policy
  toward neither pole, for example a reorganisation that neither expands nor
  cuts, or measures in both directions of comparable weight.
- "n/a": the proposal's main content does not concern the axis. Indirect or
  secondary effects do not make an axis apply.

Rules:
1. Code each measure on the axis it mainly serves. A tax or levy that is the
   instrument of an environmental or social aim is coded on that aim's axis,
   not on economy. Code economy only when intervening in the economy is the
   proposal's own aim.
2. A proposal can have values on several axes when its main content really
   spans them.
3. Judge the proposal's content. Do not reason from which side won the vote.
4. Give each value a reason of at most 25 words.

Return only a JSON object, with no text around it:
{"left_right": {"value": 1, "reason": "..."},
 "welfare": {"value": "n/a", "reason": "..."},
 "environment": {...}, "eu_openness": {...}, "migration": {...},
 "economy": {...}}
<!-- end vote_axes -->

**User template** (`prompt_sha` = sha256 of the template):

```
Vote number: {vote_id}
Voting day: {date}
Type: {type}
Official title (German): {title_de}
Official title (French): {title_fr}
Short title (English): {title_en}
```

`type` is written out in words: `popular initiative`, `mandatory referendum`,
`optional referendum`. `title_en` is Swissvotes' `titel_kurz_e`.

## Part B — article stance

One call per (article, vote, model). The construct is the project's tone
construct: what the article does to a reader, not what any actor in it thinks.

<!-- begin article_stance -->
You read one news article about a Swiss federal popular vote. Decide which way
the article, read as a whole, pushes an ordinary reader on the proposal named
above it: toward voting YES, toward voting NO, or neither.

Labels:
- "pro": read as a whole, the article leaves the reader more inclined to vote
  YES.
- "con": read as a whole, the article leaves the reader more inclined to vote
  NO.
- "mixed": the article gives arguments for both sides, and read as a whole it
  pushes the reader neither way.
- "neutral": the article describes the proposal or its consequences without
  arguments for or against it and without evaluative framing.
- "no_argument": the article says nothing about the proposal's content or
  merits. Examples: campaign logistics, turnout, poll figures alone, the
  result alone.

What pushes a reader:
1. Which side's arguments get more space, come first, or have the last word.
2. Whether one side's arguments are answered or rebutted and the other side's
   are not.
3. Whether claims of one side are presented as facts, and those of the other
   as mere claims.
4. The framing of the headline and the lead.
5. The journalist's own evaluative words.
6. In an opinion piece, the author's conclusion.

Rules:
1. An article that gives both sides can still be "pro" or "con" if, by the
   points above, it favours one of them. Use "mixed" only when it does not.
2. Quotes count by how the article presents them: a quote given room and left
   unanswered pushes more than one that is immediately contradicted.
3. Reporting that a side leads in a poll, or won the vote, is not by itself a
   push.
4. Judge only the text. Ignore your own view of the proposal and anything you
   know about the outlet or the people named.
5. Judge the push on the proposal named above the article, even if the
   article also covers other votes.

Return only a JSON object, with no text around it:
{"label": "pro" | "con" | "mixed" | "neutral" | "no_argument",
 "evidence": "<a verbatim passage of at most 40 words from the article that best supports the label; empty string for no_argument>",
 "reason": "<at most 30 words>"}
<!-- end article_stance -->

**User template** (`prompt_sha` = sha256 of the template):

```
Proposal: {proposal_title}
Voting day: {voting_day}
Published: {local_date} ({lag_phrase})

Headline: {head}
Subheadline: {subhead}

Article:
{body}
```

- `proposal_title` is the official title in the article's language.
- `lag_phrase` is `N days before the voting day`, `on the voting day`, or
  `N days after the voting day`.
- An empty `head` or `subhead` is written as an empty string; the line stays.

## Values

| Label | Value | In B |
|---|---|---|
| `pro` | +1 | counted as pro |
| `con` | −1 | counted as con |
| `mixed` | 0 | counted, weight 2 |
| `neutral` | 0 | counted, weight 2 |
| `no_argument` | — | left out |
