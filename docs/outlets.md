# The outlet set

Status: chosen 2026-12-03, **pending the coverage check** (below). The
machine-readable list is `data/out/outlets.csv`.

We follow 15 outlets over the study window 2008–2026: 9 German-language and
6 French-language. The set is built for variety in four respects: historical
political leaning, reach, ownership group and format. Most groups pair the
same kind of outlet across languages. If two outlets of the same type and owner
end up far apart, the gap points to the language region rather than to
ideology. That is the confounder the project assumes until a diagnostic rules it
out.

## The 15 outlets

| # | Group | Outlet | Lang. | Owner | Swissdox code(s) |
|---|---|---|---|---|---|
| 1 | Reference national daily | Neue Zürcher Zeitung | de | NZZ | `NZZ` |
| 2 | Reference national daily | Le Temps | fr | Fondation Aventinus (since 2021) | `TPS` |
| 3 | Metropolitan daily | Tages-Anzeiger | de | TX Group / Tamedia | `TA` |
| 4 | Metropolitan daily | 24 heures | fr | TX Group / Tamedia | `HEU` |
| 5 | Metropolitan daily | Tribune de Genève | fr | TX Group / Tamedia | `TDG` |
| 6 | Tabloid | Blick | de | Ringier | `BLI` |
| 7 | Tabloid | Le Matin | fr | TX Group / Tamedia | `TLM` → `NNTLM` |
| 8 | Free commuter | 20 Minuten | de | TX Group | `ZWA` → `ZWAO` |
| 9 | Free commuter | 20 minutes | fr | TX Group | `ZWAS` → `ZWSO` |
| 10 | Public broadcaster | SRF | de | SRG SSR | `SRF` |
| 11 | Public broadcaster | RTS | fr | SRG SSR | `RTS` |
| 12 | Regional press | Aargauer Zeitung | de | CH Media | `AZM` |
| 13 | Outlet whose stance changed | Basler Zeitung | de | Tamedia since 2018 | `BAZ` |
| 14 | Partisan weekly (right) | Die Weltwoche | de | Roger Köppel | `WEW` |
| 15 | Partisan weekly (left) | WOZ Die Wochenzeitung | de | cooperative | `WOZ` |

`A → B` means one series spliced from two codes: the print code up to the month
its print edition stops, then the online code. Le Matin's print edition stopped
in 2018 and the 20 Minuten / 20 minutes print editions in 2025. The format change
at the splice is flagged in every series that crosses it.

## Why each group

**Reference national dailies.** The quality paper of each region, both
liberal-leaning, and the ones politicians and other journalists read. They
anchor the "elite" end of the agenda.

**Metropolitan dailies.** High-circulation papers for Zurich, Lausanne and
Geneva, commonly described as centre-left. All three are Tamedia and share
content, which makes them the cleanest cross-language pairing. It also means
part of their co-positioning may simply be shared copy, which has to be
controlled for.

**Tabloids.** Mass-audience, personality-driven coverage, included for format
variety: tabloids decide who gets visibility in their own way.

**Free commuter papers.** The largest reach in the country, a young readership,
fairly neutral editorially. One brand in both languages, so the most direct test
of the language effect.

**Public broadcasters.** Bound by law to balance, publicly funded, and outside
the private groups. A neutral reference in each region.

**Regional press.** CH Media, the third large private group, with a central
Swiss lowlands readership rather than a big-city one. Commonly described as
centre to centre-right.

**Outlet whose stance changed.** The Basler Zeitung was linked to Blocher and
moved right from 2010 to 2018, then Tamedia bought it. This documented shift is
used only after the fact, as a check that the method sees a change. It is never
used to tune the method.

**Partisan weeklies.** The clearest right and left ends of the spectrum. Without
them the set has almost no political extremes. Their weakness is volume, a few
thousand articles a year, so some votes will have very few articles.

## Known limits

- **French ownership is narrow.** 4 of the 6 French-language outlets are
  Tamedia. La Liberté, Le Nouvelliste and Le Courrier, the independent and
  left-leaning French papers, are not in Swissdox.
- **The political extremes are German only.** Weltwoche and WOZ have no French
  counterpart in the corpus, so the left–right ends of the set rest on German
  outlets. The report must say so.
- **The labels in this document are descriptions, not data.** "Centre-left",
  "right-populist" and the like explain why an outlet was picked. They are
  never a reference for checking the estimated positions.

## The coverage check, and what happens if an outlet fails it

The coverage periods Swissdox lists are an upper bound: some codes return
nothing for years they claim to cover. Before the set is final, each series is
counted per year, 2008–2026, on real pulls. **The inclusion thresholds are fixed
in writing before those counts are read**, in the spec of the coverage check.

An outlet that fails is replaced by the first reserve of the same kind and the
same language. If there is none, it is dropped, and the report states the gap.

Reserve list, in order:

1. SonntagsBlick (`SBLI`), de, Ringier, Sunday tabloid
2. NZZ am Sonntag (`NZZS`), de, NZZ, Sunday paper
3. St. Galler Tagblatt (`SGT`), de, CH Media, regional, Eastern Switzerland
4. Le Matin Dimanche (`TLMD`), fr, Tamedia, Sunday paper

## Deliberately not included

- **More Tamedia or CH Media regional titles** (Berner Zeitung, Der Bund,
  Luzerner Zeitung, …). They share copy with titles already in the set, so they
  would look co-positioned by construction, and they would push the
  German/French split further from balance. **One exception, as a check:** Der
  Bund (`BU`) may be run next to Tages-Anzeiger. The method should place two
  outlets that share most of their copy close together. This is a sanity check,
  not a 16th outlet in the results.
- **RSI (`RSI`, Italian).** A third language region would be the strongest way
  to separate region from ideology, but it needs Italian entity extraction and
  linking. Reconsider once the German/French pipeline works.
