"""The camp of each A-631 entity: yes, no, neutral, or none (spec § 2).

For the visualisation only, never for scoring. Camps come from outside the
tone scores, so nothing here is circular.

- Parties and associations: their recommendation on A-631 in the Swissvotes
  file (`p-*` columns, row anr 631). Codes per `codebook-de.pdf`: 1 = yes,
  2 = no, 3 = decided not to issue a recommendation, 5 = free vote. 3 and 5
  both mean "neither camp" and become `neutral`. The column -> entity link is
  written by hand below (COLUMN_ENTITY); the camp itself is the file's.
- Organisations named in the free-text `p-others_yes` / `p-others_no` cells
  are matched to entities by hand (OTHERS_ENTITY), with source `swissvotes`.
- Persons: their party at the vote date through Wikidata P102 (member of
  political party), then that party's camp. A person whose party has no camp,
  or who has no P102 valid at that date, stays `none` and is counted.
- A short list of official actors is coded by hand, `source = manual`.
- Everything left is `none` with `source = unassigned`: not reviewed, never
  guessed.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd

from .config import DATA_INTERIM, DATA_REVIEW
from .linking import WikidataCache
from .sources import swissvotes as sv

ANR = "631"
VOTE_DATE = date(2020, 9, 27)
CAMPS_FILE = DATA_REVIEW / "a631_camps.csv"
CODES = {1.0: "yes", 2.0: "no", 3.0: "neutral", 5.0: "neutral"}

# Swissvotes column -> the entity QID it stands for in our A-631 table.
COLUMN_ENTITY = {
    "p-svp": "Q385258",  # Schweizerische Volkspartei
    "p-fdp": "Q202638",  # FDP.Die Liberalen
    "p-sps": "Q303745",  # Sozialdemokratische Partei der Schweiz
    "p-gps": "Q659739",  # Grüne Schweiz
    "p-cvp": "Q659461",  # Christlichdemokratische Volkspartei (pre-2021)
    "p-glp": "Q545900",  # Grünliberale Partei
    "p-bdp": "Q151768",  # Bürgerlich-Demokratische Partei (pre-2021)
    "p-evp": "Q667718",  # Evangelische Volkspartei
    "p-edu": "Q667836",  # Eidgenössisch-Demokratische Union
    "p-eco": "Q680738",  # economiesuisse
    "p-sgv": "Q693891",  # Schweizerischer Gewerbeverband
    "p-sav": "Q2256616",  # Schweizerischer Arbeitgeberverband
    "p-sbv": "Q2256617",  # Schweizer Bauernverband
    "p-sgb": "Q668944",  # Schweizerischer Gewerkschaftsbund
    "p-travs": "Q661385",  # Travail.Suisse
}
# Names in p-others_yes / p-others_no -> entity QID.
OTHERS_ENTITY = {
    "AUNS": "Q353975",  # Aktion für eine unabhängige und neutrale Schweiz
    "Operation Libero": "Q20012632",
    "Swissmem": "Q499102",
    "Kantonsregierungen AG": "Q98496807",  # Regierungsrat des Kanton Aargau
}
# A P102 party that is not a Swissvotes column but stands for one on the vote
# date: P102 often names the party a person belongs to *now*, with no dates.
PARTY_ALIAS = {
    "Q13850128": "Q202638",  # FDP (merged into FDP.Die Liberalen in 2009)
    "Q100934025": "Q659461",  # Die Mitte (2021) <- CVP; BDP, its other half, was no too
    "Q1254507": "Q659739",  # Grünes Bündnis Bern, a section of Grüne Schweiz
}
# Hand-coded: the official recommendation of the federal authorities (rejection,
# as printed in the voting booklet), and actors that are no side of the vote.
MANUAL = {
    "Q30917": ("no", "Federal Council recommended rejection"),
    "Q684719": ("no", "Federal Assembly recommended rejection"),
    "Q676078": ("no", "National Council: chamber of the Federal Assembly"),
    "Q609037": ("no", "Council of States: chamber of the Federal Assembly"),
    "Q458": ("none", "the EU is the object of the vote, not a side"),
    "Q39": ("none", "Switzerland as a state"),
}


def recommendations(dataset: Path) -> dict[str, str]:
    """Swissvotes column or others-name -> camp, for anr 631."""
    row = next(r for r in sv.load(dataset) if r["_anr"] == ANR)
    assert row["_date"] == VOTE_DATE, row["_date"]
    out = {}
    for col in COLUMN_ENTITY:
        code = sv._num(row.get(col))
        if code is not None:
            out[col] = CODES.get(code, f"code_{code:g}")
    for side, cell in (("yes", "p-others_yes"), ("no", "p-others_no")):
        names = [n.strip() for part in row[cell].split(";") for n in part.split(",")]
        for name in OTHERS_ENTITY:
            if name in names or any(name in n for n in names):
                out[name] = side
    return out


def _time(q: dict) -> date | None:
    v = q.get("datavalue", {}).get("value", {})
    raw = v.get("time") if isinstance(v, dict) else None
    if not raw:
        return None
    y, m, d = raw.lstrip("+").split("T")[0].split("-")
    return date(int(y), max(int(m), 1), max(int(d), 1))


def party_at(entity: dict, when: date) -> str | None:
    """The P102 party valid on `when`; preferred rank wins a tie."""
    valid = []
    for claim in entity.get("claims", {}).get("P102", []):
        if claim.get("rank") == "deprecated":
            continue
        party = claim["mainsnak"].get("datavalue", {}).get("value", {}).get("id")
        quals = claim.get("qualifiers", {})
        start = min((_time(q) for q in quals.get("P580", []) if _time(q)), default=None)
        end = max((_time(q) for q in quals.get("P582", []) if _time(q)), default=None)
        if party and (start is None or start <= when) and (end is None or when <= end):
            valid.append((claim.get("rank") != "preferred", party))
    return sorted(valid)[0][1] if valid else None


def build_camps(entities: pd.DataFrame, dataset: Path) -> tuple[pd.DataFrame, dict]:
    reco = recommendations(dataset)
    camp: dict[str, tuple[str, str]] = {}
    for col, qid in COLUMN_ENTITY.items():
        if col in reco:
            camp[qid] = (reco[col], "swissvotes")
    for name, qid in OTHERS_ENTITY.items():
        if name in reco:
            camp[qid] = (reco[name], "swissvotes")
    for qid, (c, _) in MANUAL.items():
        camp.setdefault(qid, (c, "manual"))

    persons = entities[(entities["kind"] != "organization") & entities["qid"].notna()]
    wd = WikidataCache(DATA_INTERIM / "wikidata_cache.jsonl")
    fetched = wd.entities(sorted(set(persons["qid"])))
    party_of = {q: party_at(fetched.get(q, {}), VOTE_DATE) for q in persons["qid"]}
    party_of = {q: PARTY_ALIAS.get(p, p) for q, p in party_of.items()}
    party_camp = {qid: c for qid, (c, src) in camp.items() if src == "swissvotes"}

    rows, stats = [], {"persons": 0, "persons_no_party": 0, "persons_party_no_camp": 0}
    for e in entities.itertuples():
        if e.entity in camp:
            c, src = camp[e.entity]
        elif e.kind != "organization":
            stats["persons"] += 1
            party = party_of.get(e.qid) if isinstance(e.qid, str) else None
            if party is None:
                stats["persons_no_party"] += 1
                c, src = "none", "unassigned"
            elif party in party_camp:
                c, src = party_camp[party], "wikidata_p102"
            else:
                stats["persons_party_no_camp"] += 1
                c, src = "none", "unassigned"
        else:
            c, src = "none", "unassigned"
        rows.append({"entity": e.entity, "camp": c, "source": src})
    out = pd.DataFrame(rows).sort_values("entity").reset_index(drop=True)
    stats["recommendations"] = reco
    stats["party_of_persons"] = {k: v for k, v in party_of.items() if v}
    return out, stats


def main() -> None:
    """`.venv/bin/python -m mediapos.camps`: write data/review/a631_camps.csv."""
    entities = pd.read_parquet(DATA_INTERIM / "remote_inputs" / "entities.parquet")
    camps, stats = build_camps(entities, sv.download())
    assert len(camps) == len(entities) and camps["entity"].is_unique
    camps.to_csv(CAMPS_FILE, index=False)
    print(f"{len(camps)} entities -> {CAMPS_FILE.name}")
    print(camps.groupby(["source", "camp"]).size().to_string())
    print(f"manual rows: {(camps['source'] == 'manual').sum()}")
    print(
        f"persons: {stats['persons']}, no P102 party at {VOTE_DATE}: "
        f"{stats['persons_no_party']}, party without a camp: "
        f"{stats['persons_party_no_camp']}"
    )


if __name__ == "__main__":
    main()
