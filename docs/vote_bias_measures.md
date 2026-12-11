# Vote bias measures

This doc lists the measures of how an outlet covers federal popular votes, and
the scope each one is computed at. It is one of the project's families of bias
measures (see `CLAUDE.md`, *What we are looking for*).

**What it measures.** For a given timeframe, each article about a vote is
labelled by the effect it has on a reader: does it leave them more favourable,
less favourable, or neither towards the proposal? The label is not aimed at
any particular actor. The labels are added up per outlet and vote, then
projected onto political axes using a fixed description of each vote (what a
"yes" means in left–right and thematic terms). Two further strands sit beside
this chain: how much each outlet covers each vote, and which parties it gives
a voice to.

The measures build on each other: **article → outlet × vote → outlet over a
period**. Coverage is measured per vote. Party visibility is measured per
party.

## Step 0 — Vote description (scope: vote)

Coded once per vote, independently of any article.

| Element | Source | Value |
|---|---|---|
| Left–right direction | Three LLMs, majority of 2 (`docs/vote_stance_spec.md`); checked against a rule on the party recommendations in Swissvotes | +1 if a yes moves toward the left position, −1 toward the right, 0 if it moves neither way, *n/a* if the axis does not apply |
| Thematic vector (5 cells) | Extension of Marquis; three LLMs, majority of 2 | Per axis: +1 if a yes moves toward the positive pole, −1 if it moves away, 0 if the vote concerns the axis but moves neither way, *n/a* if the vote does not concern the axis |

| Axis | Positive pole |
|---|---|
| Welfare state | Expansion of benefits |
| Environment and energy | More protection |
| International openness and EU | More integration |
| Migration and asylum | Fewer restrictions |
| Economy and taxation | More state intervention |

Every value is −1, 0 or +1, plus *n/a* (stored as null). The two "nothing"
values mean different things and are treated differently:

- **0** = the axis applies, but a yes moves policy neither way. It is counted:
  B\* = 0 for that vote, and it enters the means.
- ***n/a*** = the axis does not apply to the vote. It is left out of the
  averages.

A vote can have values on several axes.

The left–right direction and the thematic vector are **coding choices**. They
set the sign of the projections. They do not validate them: Swissvotes and fög
values cannot then serve as the evidence that the axes are right. That check
has to come from an independent reference (Smartvote, CHES).

## Measures

| Scope | Measure | Source | Calculation | Range |
|---|---|---|---|---|
| Article | Stance label | Marquis (scale) | The direction the article pushes a reader on the proposal, judged over the whole article | pro (+1), con (−1), neutral (0), mixed (0), no argument (excluded) |
| Outlet × vote | B index | Marquis | (pro − con) / (pro + con + 2 × (neutral + mixed)). "No argument" articles are left out | −1 (all against) to +1 (all in favour) |
| Outlet × vote | Left–right B\* | Marquis, fög direction | B × the vote's left–right direction | −1 to +1; positive = favourable to the left position |
| Outlet × vote | Thematic B\* | Marquis, extended | B × the vote's value on the axis, for each axis that is not *n/a* | −1 to +1 per axis |
| Outlet × vote | Coverage share | — | Articles by the outlet about the vote / all articles by the outlet, both counted over the vote's campaign window | 0 to 1 |
| Outlet (period) | Mean left–right B\* | Marquis | Mean of B\* over the votes whose left–right value is not *n/a* (0 counted) | −1 to +1 |
| Outlet (period) | Mean B\* per axis | Marquis | Mean of thematic B\* over the votes whose value on that axis is not *n/a* (0 counted) | −1 to +1, one score per axis |
| Vote | Attention | Udris | Number of articles about the vote, all outlets together | Integer |
| Party × outlet × vote | Visibility bias | Eberl, adapted per vote | Share of the outlet's articles on the vote in which the party speaks or is addressed, minus the mean share of the other parties in that outlet for that vote | −1 to +1; positive = over-represented |
| Party × outlet (period) | Mean visibility bias | Eberl | Mean of the per-vote scores | −1 to +1 |

**Stance label: what is judged.** The label records how the article positions
a reader, not only how its arguments add up. An article can give both sides'
arguments and still frame the vote one way; that article is not "mixed". This
follows the project's tone construct (reader perception). Marquis is cited for
the label scale and the B index, not for the coding rule.

**Stance label: values.** The models give one of the five labels, and the label
is stored. It maps to a value: pro +1, con −1, neutral 0, mixed 0; "no
argument" gets no value and is left out. The five labels are kept rather than
asking directly for −1/0/+1 because B weights neutral and mixed articles
twice and excludes "no argument" articles, so it needs the distinction.

**Coverage share.** Attention counts articles. Coverage share sets them
against everything the outlet published in the same window, so a small outlet
that devotes a large part of its output to a vote can be told apart from a
large outlet that mentions it in passing. The denominator comes from the
unfiltered continuous pull (`docs/continuous_pull_spec.md`); per-week totals
are already counted in `scripts/25_vote_coverage_profile.py`.

## Optional — awaiting a decision

- **Udris tonality index** per outlet × vote: (positive − negative) / all
  articles × 100. It uses the same labels and only serves to compare against
  the fög values in Swissvotes.

## Parameters still to set

- The minimum number of articles per outlet × vote before B is computed.
- The minimum number of votes per axis before an axis mean is reported.
- The campaign window used for coverage share (and for selecting the articles
  of a vote). Notebook 04 profiled weeks −20 to +5 around the voting day.
