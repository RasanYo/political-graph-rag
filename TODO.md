# TODO

`[ ]` to do · `[.]` in progress · `[x]` done → moves to the list at the bottom.

- [ ] Select well-covered votes against criteria fixed beforehand, then collect articles by outlet and month
- [ ] Analyse the yes/no depiction gap per outlet, census the other entities, then decide on Q2/Q3

## Done

*Cut off at 3 months. Anything older lives in `DEVLOG.md`.*

- [x] 2026-12-11 — Code the 2021 votes on six axes and label each vote
      article pro / con / mixed / neutral / no argument with three LLMs, then
      compute B and B* per outlet × vote — spec in `docs/vote_stance_spec.md`;
      notebook 06. 3,024 pairs, 9,522 calls. Gate fails (α 0.606 de / 0.657
      fr < 0.667): B is exploratory. Left–right check passes (9/11); fög
      ρ 0.90 in both languages; evidence check fails for gpt-oss and GLM.
- [x] 2026-12-04 — Draw how each outlet depicts the yes and no camps of each
      2021 vote — organisations only, `overall` sign, three figures in
      notebook 05; spec in `docs/depiction_camp_figures_spec.md`. Exploratory.
      Six § 7 checks pass, rerun byte-identical. Only 18 of 195 vote × outlet
      cells are not thin; pooled, the gap is positive in 14 of 15 outlets.
- [x] 2026-12-04 — Profile monthly article counts per outlet around each vote
      to see who covers what, when — keyword hits, weeks -20..+5, 28 voting
      days, 80 proposals, 15 outlets; notebook 04. Rerun byte-identical.
      E-ID (de only) and the film law are inflated by short keywords.
- [x] 2026-12-04 — Score how each article depicts each entity it mentions,
      towards the actor only — 2021 votes, masked, itemised codebook v2; spec
      in `docs/depiction_spec.md`. 24,536 pairs, 83,508 calls, $48.28.
      Negative for the construct: the six-item index fails (α 0.521 de /
      0.475 fr); only a two-item index (`outcome`, `competence`) passes after
      the agreement rule (0.768 / 0.776), on 20 % / 16 % of pairs; no outlet
      difference beyond chance. Mistral replaced by GPT-6 Luna after P2.
- [x] 2026-12-04 — Extract entities, link them to Wikidata, and tag each as
      vote actor or other — 2021 votes, DeepSeek V4.1 Flash passes the gate;
      5,361 entities, 80–81 % of mentions under a QID; FDP and SP lack an
      actor QID; $1.38.
- [x] 2026-12-04 — Store the vote-filter ids in Supabase (`articles`,
      `article_votes`, no text) — 9,658 rows each, read back exactly.
- [x] 2026-12-04 — Filter the corpus to the articles mainly about a vote —
      scope cut to 2020–2024; no candidate passes the bar (Haiku 5.5 recall
      0.849 / 0.837 on the A-631 test half), verdict negative; exploratory run
      keeps 9,658 of 17,516 candidates, V2 κ 0.80, V3 ρ 0.75; $6.61.
- [x] 2026-12-04 — Extend the continuous pull to 2026-12-02 so the last voting
      day's window is whole — 2026Q4 pulled again (+1,730 articles, Oct–Nov
      unchanged), hard checks 1–5 pass, 41/41 Storage objects read back.
- [x] 2026-12-04 — Pull every article of the outlet set continuously,
      2017-01 → 2026-11, and store it as Parquet and in Supabase — 40
      quarters, 3,729,539 articles, 4.08 GB of archives and 5.0 GB of
      Parquet; hard checks 1–5 pass, 41/41 Storage objects read back with
      their sha256, `corpus_pulls` (40) and `outlet_month_counts` (2,737)
      filled. Two calibration-window counts moved by more than 1 % (NZZ,
      NZZS, March 2023).
- [x] 2026-12-04 — Check Swissdox coverage of the 15 outlets, thresholds
      written before the counts — all 15, the 4 reserves and Der Bund pass
      on 2017-01 → 2026-09 with no thin or empty month; no replacement.
      2008–2016 not checked.
- [x] 2026-12-04 — Test which relevance method (keywords, embeddings, full-text
      LLM) is good enough on the A-631 review — spec in
      `docs/relevance_method_test_spec.md`. None sufficient; closest M1
      keywords (P 0.812, R 0.854, count error +5.2 %, BU +40 %, NZZ −32 %).
      M2 bge-m3: P 0.749, R 0.930, +24 %. M3 Haiku full text: P 0.787,
      R 0.980, +24.5 %, five outlets over 25 %. $1.03.
- [x] 2026-12-03 — Fix the study window: 2008–2026, every federal vote kept —
      168 votes on 60 voting days (2008-02-24 → 2026-11-29).
- [x] 2026-12-03 — Inventory all federal votes since 2000 from Swissvotes,
      with party recommendations as ground truth — 243 proposals on 85 days
      (2000-03-12 → 2026-11-29), results from BFS, recommendations of 46
      actors from Swissvotes, cross-checked against BFS T 17.03.01.04 (2,700
      of 2,839 cells agree). Four tables + raw files in Supabase, read back
      identical. Sub-step 3 (visualisation) dropped.
- [x] 2026-12-02 — Measure with three LLMs how each outlet depicts each actor —
      A-631 DE, with and without name masking; spec in
      `docs/tone_llm_spec.md`. 18,462 calls + 300 replicates, $8.16. Negative
      result: α = 0.550 < 0.667 and name effect β = −0.079, CI excludes 0. Tone
      does not weight the graph.
- [x] 2026-12-02 — Upload the LLM tone inputs to Supabase (A-631, DE) — 343
      articles, 9,139 mentions, 621 entities and their manifest in a private
      bucket, every span checked against its text, hashes identical after the
      round trip. Tables `tone_runs`/`tone_calls` created, RLS with no policy:
      only the secret key gets in.
- [x] 2026-11-04 — Slim down notebook 02 — the computation moves into
      `mediapos`, the notebook keeps the steps and the tables, and each module
      has its tests.
- [x] 2026-09-14 — The bootstrap event repertoire
      20 events (8 popular votes, 4 Federal Council elections, 3 Swiss
      off-calendar, 1 consensual control, 4 international as diagnostics),
      chosen by a mechanical rule on polarisation × Röstigraben. 304 entity
      rows, 65 QIDs, none matched by string. Two runs give byte-identical CSVs.
      20 Swissdox queries validated, zero articles downloaded.

- [x] 2026-09-11 — The Python environment and the dependency manifest
      Python 3.12 in `.venv`, `pyproject.toml` + `uv.lock` versioned, the
      `mediapos` package under `src/` installed editable. Rebuilt from scratch
      with `uv sync --frozen` to check the lock is enough.

- [x] 2026-09-11 — The topic is framed
      political positioning of Swiss media through the *visibility* of actors,
      not content. The proposal lives in `docs/proposal.md`, the rules that
      follow from it in `CLAUDE.md` — including the honest scope: we
      characterise co-positioning, we prove no contagion.
- [x] 2026-09-11 — Tooling ported from `ai-trading-algo`
      `TODO.md` and `DEVLOG.md` as board and trace, the generic `.claude/`
      (commands, sub-agents, `ship-feature` skill, Python rules, DEVLOG hook
      after merge), and Ralph enabled. What was trading-specific — the
      `strategy-*`, `data-sourcing`, `audit-bias` skills — did not follow.
