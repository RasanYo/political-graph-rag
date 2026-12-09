# Spec — scouting the sources for the federal vote inventory

**Status:** draft, 2026-12-03. **Board line:** "Inventory all federal votes
since 2000 from Swissvotes, with party recommendations as ground truth".
**This is sub-step 1 of 3** on branch `feat/vote-inventory`:

| Sub-step | Branch (cut from `feat/vote-inventory`) | Output |
|---|---|---|
| 1. Scout sources, design storage | `feat/vote-inventory-scouting` | `docs/vote_inventory_sources.md` (this spec) |
| 2. Fetch and store | `feat/vote-inventory-fetch` | script + Supabase tables + manifest |
| 3. Visualise | `feat/vote-inventory-viz` | a view of the inventory |

Each sub-branch merges back into `feat/vote-inventory` through a PR; the parent
merges into `develop` once all three are done.

## 1. Goal

Find the most reliable, preferably **official**, sources for:

1. **The calendar:** every federal popular vote (*eidgenössische
   Volksabstimmung* / *votation fédérale*) since 2000-01-01 — date, number,
   title (DE/FR), type (mandatory referendum, optional referendum, popular
   initiative, counter-proposal, tie-break question).
2. **The results:** national yes share, turnout, cantonal results and the
   cantons' majority — the outcome each vote actually had.
3. **The party recommendations** (*Parolen* / *mots d'ordre*): per vote, the
   recommendation of each national party (and the main associations, if
   available) — yes / no / free vote / none issued.

Item 3 is the **ground truth**. Per `CLAUDE.md`, it validates latent axes, it
never tunes them. The report must say where each recommendation comes from,
because a secondary compilation is only as good as its coding.

Then propose **how sub-step 2 fetches them and how they are stored**.

## 2. Rules for the search

- **Start from scratch.** Do not read, reuse or cite what is already under
  `data/` (in particular `data/raw/swissvotes/`). The point is an independent
  scouting.
- **Search wide, with both tools:** Exa (`web_search_exa`, `web_fetch_exa`)
  and Firecrawl (`firecrawl_search`, `firecrawl_scrape`). Query in English,
  German and French. Open each candidate and check what it really serves; a
  search snippet is not evidence.
- **Rank by authority:** federal administration (Federal Chancellery, Federal
  Statistical Office, opendata.swiss) > academic reference datasets
  (e.g. Swissvotes / Année Politique Suisse, University of Bern) > media or
  aggregators. Media and aggregators may appear only as cross-checks.
- **For each candidate, establish:** what it covers (calendar, results,
  recommendations), time span, languages, granularity (national / canton /
  commune), format and access (API, CSV, JSON, PDF, HTML only), update
  cadence, licence and citation requirement, codebook.
- **Spot-check one vote** across the retained sources (e.g. the
  2020-09-27 Begrenzungsinitiative): same date, same result, same party
  recommendations? Report any disagreement.
- **Downloads:** nothing into `data/` or git. If a file must be opened to
  check its columns, use a scratch directory outside the repo.

## 3. Deliverable — `docs/vote_inventory_sources.md`

Short and plain, in English, ~1–2 pages. Three sections:

1. **Sources.** A table or list: link · who publishes it · what it covers ·
   format/access · licence. Mark the one retained for each of calendar,
   results and recommendations, and say in one line why. Include the codebook
   link and the meaning of the recommendation codes.
2. **How we fetch it.** Concrete endpoints or download URLs, whether a stable
   identifier links the sources (e.g. the vote number *Vorlagennummer*), and
   what sub-step 2's script does: download → verify (hash, row counts,
   expected vote count since 2000) → normalise → upload. Note any pitfall
   found (encoding, missing values, renamed parties such as CVP → Die Mitte,
   BDP merger, file versioning).
3. **How we store it (Supabase).** A proposed schema, e.g.:
   - `votes` — the calendar: `vote_id` (official number), `date`,
     `title_de`, `title_fr`, `type`, `source_url`.
   - `vote_results` — `vote_id`, `level` (`national` / `canton`), `unit`,
     `yes_share`, `turnout`, `accepted`.
   - `party_recommendations` — long format: `vote_id`, `actor_code`,
     `actor_name`, `recommendation` (`yes` / `no` / `free` / `none`),
     `source`; plus a column reserved for the actor's Wikidata QID, since
     cross-lingual entity linking reconciles these actors with the article
     graph.
   - The raw downloaded files in a private bucket with a `manifest.json`
     (source URL, download date, sha256, row counts), following the pattern
     of `scripts/06_upload_tone_inputs.py` and `supabase/migrations/`.

   Adjust the schema to what the sources actually provide; justify any change.

## 4. Done when

- `docs/vote_inventory_sources.md` exists, every claim in it backed by a link
  that was opened, not just found.
- Each of calendar, results and recommendations has one retained source, or
  the report says plainly that no adequate source exists and what the
  fallback is.
- The spot-check vote is reported.
- No code, no data, no migration: those are sub-step 2.
- Committed on `feat/vote-inventory-scouting`, PR into `feat/vote-inventory`.

## 5. Out of scope

Fetching the full data, creating tables, choosing the study window or the
votes per year (next board line), any visualisation.
