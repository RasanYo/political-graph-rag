# Spec — how each outlet depicts the yes and no camps of a vote, in three figures

**Status:** draft, 2026-12-04. **Slice:** the 13 federal proposals voted in
2021, German and French, as already scored by `docs/depiction_spec.md`. No new
model call, no new article. **Exploratory:** every figure is labelled so (§ 5).

## 1. Question, and what the figures cannot say

For one vote, does an outlet depict the organisations that recommended **yes**
more or less favourably than those that recommended **no**? Or does it stay
neutral towards both? We show it first per outlet and vote, then across
outlets on the same vote, then across all 2021 votes.

**What a gap means.** It describes how an outlet *treats* the two camps'
actors. It is not the outlet's position on the vote, and it is not evidence of
intent, influence or contagion. Titles and captions say "depiction of the yes
camp's organisations", never "outlet supports yes".

**Why exploratory.** The score used here, `overall`, failed the inter-model
agreement bar in the depiction run: α 0.537 de and 0.487 fr, below 0.667. The
two-item `index` passed, but it is dominated by `outcome` (the actor won or
lost). Comparing camps with it would mostly show which camp won the vote, so it
is not used here. This decision was taken on 2026-12-04, before any figure.

## 2. Inputs and selection

One source, local and gitignored: `data/interim/depiction/pairs.parquet`, one
row per (article, entity, condition, replicate). It holds scores and metadata,
no text. Outlet names and languages come from `data/out/outlets.csv`. Vote
metadata comes from `data/raw/swissvotes/swissvotes_dataset.csv`, joined on
`anr` = `vote_id` (638–650): `datum`, the short English title `titel_kurz_e`
and the result `annahme` (1 accepted, 0 rejected).

Rows kept:

| Filter | Value | Why |
|---|---|---|
| `condition` | `masked` | the primary score of the depiction run |
| `replicate` | `0` | replicate 1 exists only for the 300-pair stability sample |
| `kind` | `organization` | ground truth is the organisation's own Swissvotes recommendation; persons only inherit their party's, which is wrong for dissenters (decided 2026-12-04) |
| `camp` | `yes`, `no`, `neutral` | `neutral` is a free-vote recommendation; third parties (`none`) are out of scope for now |

Expected volume, read on 2026-12-04: 1,067 yes, 1,235 no and 98 free-vote
organisation pairs. The script asserts these counts and stops if they differ.

**Outlets.** The two spliced series are merged into one outlet each, as in
`docs/outlets.md`: `ZWA` + `ZWAO` → 20 Minuten, `ZWAS` + `ZWSO` → 20 minutes.
That gives 15 outlets. Each outlet is labelled with its name and its language
in brackets: "Blick (de)", "Le Temps (fr)". There is no other language
treatment for now.

**Window.** The one the depiction run already has: articles from 56 days
before to 3 days after the voting day. No extension.

## 3. Measures

**Unit.** One scored pair = one organisation in one article.

**Category of a pair**, from the sign of `overall`:
- `favourable` if `overall` > 0;
- `neutral` if `overall` = 0;
- `unfavourable` if `overall` < 0;
- `n/a` if `overall` is missing. These pairs are counted and reported, but
  left out of every share.

**For each cell** (vote × outlet × camp, and pooled over votes as outlet ×
camp):

| Column | Definition |
|---|---|
| `n_pairs` | pairs in the cell, `n/a` included |
| `n_scored` | pairs with a category other than `n/a` |
| `n_articles` | distinct articles behind the scored pairs |
| `n_fav`, `n_neu`, `n_unf` | counts per category |
| `p_fav`, `p_neu`, `p_unf` | shares of `n_scored` |
| `net` | `p_fav − p_unf`, in [−1, 1] |
| `net_lo`, `net_hi` | 90 % bootstrap interval of `net` |

**For each outlet × vote** (and pooled), on the yes and no camps only:

| Column | Definition |
|---|---|
| `gap` | `net(yes) − net(no)`; positive means the yes camp's organisations are depicted more favourably |
| `gap_lo`, `gap_hi` | 90 % bootstrap interval of `gap` |
| `thin` | true if either camp has `n_scored` < 10 |

**Bootstrap.** Mentions in one article are not independent: an article often
names several organisations of the same camp. So we resample **articles**, with
replacement, within the outlet × vote (within the outlet, across votes, for the
pooled cells). Each resampled article keeps all its pairs, in both camps. This
uses 2,000 resamples, seed 0, and the percentile interval. `gap` is computed on
each resample, so its interval accounts for the two camps sharing articles.

**Thin cells.** The threshold of 10 scored pairs per camp was fixed on
2026-12-04, before the figures. On the volumes read that day, only about 69 of
334 vote × outlet × camp cells reach it. Most single-vote cells will therefore
be grey. The pooled view is where volume becomes readable.

**Pooling.** A pooled cell adds up the pairs of all 13 votes. A vote with more
coverage weighs more. This is a choice, stated in the figure caption.

## 4. The three figures

All figures use matplotlib, a fixed outlet order within each figure and no
quotes from the articles. Camp colours (yes / no) are never reused for the
favourable / unfavourable categories. The palette is diverging for categories
and gaps, with neutral in grey, and it must read in black and white.

### Figure 1 — one outlet, one vote: diverging stacked bars

- **One horizontal bar per camp**: yes, no, and free vote when the cell has
  pairs.
- The bar is centred on the middle of `neutral`: `unfavourable` extends left,
  `favourable` extends right, and `neutral` is split equally on both sides of
  0. The x axis is a share, from −1 to 1.
- `n_scored` is written at the end of each bar, with `n/a` in brackets when it
  is above 0.
- A cell with `n_scored` < 10 is drawn in faded colours with hatching.
- Layout: **one figure per vote**, as small multiples with one panel per outlet
  (15 panels, the same order on every vote, German outlets first then French).
  A panel with no pair says "no organisation of either camp mentioned".
- **One more figure, pooled over the 13 votes**, in the same layout.

### Figure 2 — all outlets, one vote: dumbbell plot

- **One row per outlet.** On each row, a filled point is `net(yes)` and a
  hollow point is `net(no)`. A segment joins them. Each point has its 90 %
  interval as a thin line.
- The x axis is net tone, from −1 to 1, with a vertical line at 0.
- Rows are sorted by `gap`, descending. Thin rows (`thin` true) go to the
  bottom, in grey, still sorted.
- At the right margin: `gap` with its interval, and `n_scored` yes / no.
- An outlet with no pair in either camp is listed at the bottom with "—".
- One figure per vote, plus one pooled over the 13 votes.

### Figure 3 — overview: heatmap outlet × vote

- **Rows** are the 15 outlets, in the order of figure 1. **Columns** are the 13
  votes, in date order, labelled by short English title and date. A last column
  shows the pooled value, separated by a gap.
- **Colour** is `gap`, on a diverging scale symmetric around 0 and capped at
  ±1.
- **Thin cells are left blank**: white, with "·". A cell whose 90 % interval
  contains 0 is hatched.
- The value is written in each non-blank cell, to two decimals.
- A strip above the columns gives the vote result (accepted / rejected). This
  matters because a camp that wins may be depicted more favourably. Comparing
  outlets *within* one vote is therefore cleaner than comparing votes.

## 5. Labelling and honesty

- Every figure title ends with "— exploratory: `overall` below the agreement
  bar (α 0.54 de / 0.49 fr)".
- The caption names the slice: "2021 votes, organisations with a Swissvotes
  recommendation, masked scores, articles J−56 to J+3".
- The words "supports", "favours the yes" or "bias towards" are never applied
  to an outlet. The words are "depicts the yes camp's organisations more
  favourably".
- The notebook opens with the § 1 caveats and closes with what the figures
  cannot answer:
  - the scores are not validated against readers;
  - language and owner are collinear on the French side (`docs/outlets.md`);
  - a gap within one vote may reflect which organisations each outlet
    quotes, not only how it treats them.

## 6. Code layout

| Path | Role |
|---|---|
| `scripts/26_depiction_camp_profile.py` | reads `pairs.parquet` and the Swissvotes file, applies § 2–3, writes `data/out/depiction_camp_profile.parquet` (one row per cell, counts and shares only) and `data/out/depiction_camp_profile.json` (manifest: sha256 of both inputs, filters, counts, seed, resamples, threshold, git commit) |
| `scripts/make_camp_notebook.py` | builds `notebooks/05_depiction_by_camp.ipynb`, like `make_coverage_notebook.py`, then `nbconvert --execute --inplace` |
| `notebooks/05_depiction_by_camp.ipynb` | reads only the two `data/out` files, draws § 4 |

The output tables hold counts and shares only. There is no article id, no
quote and no text, so they can be committed. The executed notebook carries no
article text in its outputs.

## 7. Checks

Run by the script, printed, and stored in the manifest:

1. Row counts after each filter match § 2 (1,067 / 1,235 / 98), or the script
   stops.
2. In every cell, `n_fav + n_neu + n_unf = n_scored` and
   `n_scored + n_na = n_pairs`.
3. Summed over votes, each outlet × camp cell equals its pooled cell.
4. The sum of `n_pairs` over all cells equals the number of selected pairs.
5. For one cell chosen by seed, `net` and `gap` are recomputed by hand in the
   notebook from `pairs.parquet` and match the table.
6. Two runs of the script give byte-identical output files.

## 8. Out of scope

- Persons, and third-party entities (`camp = none`).
- Any window other than J−56 … J+3, and any vote outside 2021.
- Any statistical test across outlets beyond the bootstrap intervals. With
  most cells thin, a formal test would be underpowered.
- Using `gap` as a feature of the outlet–actor graph.
