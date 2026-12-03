"""The federal vote inventory: every popular vote from 2000 to VOTES_UNTIL.

Sources, codes, expected counts and pitfalls are argued in
`docs/vote_inventory_sources.md`; what to build is in
`docs/vote_inventory_fetch_spec.md`. In short:

- A -- BFS open-government JSON, one file per voting day: calendar, titles,
  types, national and canton results.
- B -- the Swissvotes CSV: recommendations of 46 named actors.
- C -- BFS table T 17.03.01.04: party recommendations, cross-check of B only.
  B lists the BFS among its own sources, so B/C agreement shows consistent
  coding, not independent confirmation.

Everything here is a pure function returning DataFrames or dicts. Downloads go
through `mediapos.manifest.fetch`; the script `scripts/14_vote_inventory.py`
runs the checks and the upload.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from openpyxl import load_workbook

from ..config import DATA_RAW
from ..manifest import Manifest, fetch

# Fixed, not "today": a vote held after the cutoff must not change any count.
VOTES_FROM = date(2000, 1, 1)
VOTES_UNTIL = date(2026, 11, 30)

RAW_DIR = DATA_RAW / "vote_inventory"

A_URL = "https://ogd-static.voteinfo-app.ch/v1/ogd/sd-t-17-02-{ymd}-eidgAbstimmung.json"
CKAN_URL = (
    "https://ckan.opendata.swiss/api/3/action/package_show"
    "?id=echtzeitdaten-am-abstimmungstag-zu-eidgenoessischen-abstimmungsvorlagen"
)
B_URL = "https://swissvotes.ch/page/dataset/swissvotes_dataset.csv"
# C's asset id changes with every new BFS version: one constant, here.
C_ASSET_ID = 37036722
C_URL = f"https://dam-api.bfs.admin.ch/hub/api/dam/assets/{C_ASSET_ID}/master"

LICENCE_A = "opendata.swiss terms of use, read from CKAN per resource"
LICENCE_B = "CC BY 4.0 -- Swissvotes, Annee Politique Suisse, University of Bern"
LICENCE_C = "OPEN-BY -- Federal Statistical Office (BFS)"

# A generic client name: no personal contact leaves this machine.
HEADERS = {"User-Agent": "mediapos/0.1 (research project)"}

# --------------------------------------------------------------- constants ----

# A's vorlagenArtId -> type. 3 (initiative) and 4 (initiative with a
# counter-proposal) are both initiatives; the link to the counter-proposal is
# carried by parent_vote_id.
A_TYPES = {
    1: "mandatory_referendum",
    2: "optional_referendum",
    3: "initiative",
    4: "initiative",
    5: "counter_proposal",
    6: "tie_break",
}

# A's canton number (geoLevelnummer) -> code, and the name A gives it. The name
# is asserted on every canton row of every file.
CANTONS: dict[int, tuple[str, str]] = {
    1: ("zh", "Zürich"),
    2: ("be", "Bern / Berne"),
    3: ("lu", "Luzern"),
    4: ("ur", "Uri"),
    5: ("sz", "Schwyz"),
    6: ("ow", "Obwalden"),
    7: ("nw", "Nidwalden"),
    8: ("gl", "Glarus"),
    9: ("zg", "Zug"),
    10: ("fr", "Fribourg / Freiburg"),
    11: ("so", "Solothurn"),
    12: ("bs", "Basel-Stadt"),
    13: ("bl", "Basel-Landschaft"),
    14: ("sh", "Schaffhausen"),
    15: ("ar", "Appenzell Ausserrhoden"),
    16: ("ai", "Appenzell Innerrhoden"),
    17: ("sg", "St. Gallen"),
    18: ("gr", "Graubünden / Grigioni / Grischun"),
    19: ("ag", "Aargau"),
    20: ("tg", "Thurgau"),
    21: ("ti", "Ticino"),
    22: ("vd", "Vaud"),
    23: ("vs", "Valais / Wallis"),
    24: ("ne", "Neuchâtel"),
    25: ("ge", "Genève"),
    26: ("ju", "Jura"),
}

# B's recommendation codes (codebook p. 21). 9999 = the actor did not exist:
# no row. 66 is only used 1848-1969.
RECOMMENDATION = {
    "1": "yes",
    "2": "no",
    "3": "none",
    "4": "blank",
    "5": "free",
    "8": "prefer_counter",
    "9": "prefer_initiative",
    ".": "unknown",
}
NOT_EXISTING = "9999"
KNOWN_CODES = frozenset(RECOMMENDATION) | {NOT_EXISTING}

# The 46 actors of B, in B's column order. German names: Swissvotes codebook
# (codebook-de.pdf, pp. 21-23, the 2026 edition), which gives the current name
# or the last one before dissolution. The codebook exists in German only (its
# -fr URL serves the same bytes), so the French names are the organisations'
# own French names, not the codebook's.
ACTORS: dict[str, tuple[str, str, str]] = {
    # code: (name_de, name_fr, kind)
    "fdp": ("Freisinnig-demokratische Partei (FDP.Die Liberalen)",
            "Parti libéral-radical (PLR.Les Libéraux-Radicaux)", "party"),
    "sps": ("Sozialdemokratische Partei", "Parti socialiste", "party"),
    "svp": ("Schweizerische Volkspartei", "Union démocratique du centre", "party"),
    "mitte": ("Die Mitte", "Le Centre", "party"),
    "evp": ("Evangelische Volkspartei", "Parti évangélique", "party"),
    "gps": ("Grüne Partei der Schweiz", "Les Vert-e-s suisses", "party"),
    "glp": ("Grünliberale Partei", "Parti vert'libéral", "party"),
    "pda": ("Partei der Arbeit", "Parti suisse du Travail", "party"),
    "sd": ("Schweizer Demokraten", "Démocrates suisses", "party"),
    "edu": ("Eidgenössisch-Demokratische Union", "Union démocratique fédérale",
            "party"),
    "fps": ("Autopartei", "Parti des automobilistes", "party"),
    "lega": ("Lega dei Ticinesi", "Lega dei Ticinesi", "party"),
    "kvp": ("Katholische Volkspartei", "Parti populaire catholique", "party"),
    "mcg": ("Mouvement Citoyens Genevois", "Mouvement Citoyens Genevois", "party"),
    "ucsp": ("Christlichsoziale Partei der Schweiz (von der CVP unabhängige CSP)",
             "Parti chrétien-social suisse", "party"),
    "cvp": ("Christlichdemokratische Volkspartei", "Parti démocrate-chrétien",
            "party"),
    "bdp": ("Bürgerlich-Demokratische Partei", "Parti bourgeois-démocratique",
            "party"),
    "lps": ("Liberale Partei der Schweiz", "Parti libéral suisse", "party"),
    "ldu": ("Landesring der Unabhängigen", "Alliance des Indépendants", "party"),
    "poch": ("Progressive Organisationen der Schweiz",
             "Organisations progressistes de Suisse", "party"),
    "rep": ("Schweizerische Republikanische Bewegung", "Mouvement républicain suisse",
            "party"),
    "eco": ("Economiesuisse", "economiesuisse", "association"),
    "sgv": ("Schweizerischer Gewerbeverband", "Union suisse des arts et métiers",
            "association"),
    "sbv": ("Schweizer Bauernverband", "Union suisse des paysans", "association"),
    "sgb": ("Schweizerischer Gewerkschaftsbund", "Union syndicale suisse",
            "association"),
    "travs": ("Travail.Suisse", "Travail.Suisse", "association"),
    "sav": ("Schweizerischer Arbeitgeberverband", "Union patronale suisse",
            "association"),
    "vsa": ("Vereinigung schweizerischer Angestelltenverbände",
            "Fédération des sociétés suisses d'employés", "association"),
    "vpod": ("Verband des Personals öffentlicher Dienste",
             "Syndicat suisse des services publics", "association"),
    "voev": ("Verband öffentlicher Verkehr", "Union des transports publics",
             "association"),
    "tcs": ("Touring Club Schweiz", "Touring Club Suisse", "association"),
    "vcs": ("Verkehrs-Club der Schweiz", "Association transports et environnement",
            "association"),
    "acs": ("Automobil Club der Schweiz", "Automobile Club de Suisse", "association"),
    # The bishops' conference is listed with the associations in the codebook;
    # `conference` is kept for the intercantonal conferences below.
    "sbk": ("Schweizer Bischofskonferenz", "Conférence des évêques suisses",
            "association"),
    "ssv": ("Schweizerischer Städteverband", "Union des villes suisses",
            "association"),
    "gem": ("Schweizerischer Gemeindeverband", "Association des Communes Suisses",
            "association"),
    "kdk": ("Konferenz der Kantonsregierungen",
            "Conférence des gouvernements cantonaux", "conference"),
    "kkjpd": ("Konferenz der kantonalen Justiz- und Polizeidirektoren",
              "Conférence des directrices et directeurs des départements "
              "cantonaux de justice et police", "conference"),
    "gdk": ("Schweizerische Gesundheitsdirektorenkonferenz",
            "Conférence suisse des directrices et directeurs cantonaux de la santé",
            "conference"),
    "ldk": ("Konferenz der kantonalen Landwirtschaftsdirektoren",
            "Conférence des directeurs cantonaux de l'agriculture", "conference"),
    "vdk": ("Konferenz kantonaler Volkswirtschaftsdirektorinnen und "
            "Volkswirtschaftsdirektoren",
            "Conférence des chefs des départements cantonaux de l'économie publique",
            "conference"),
    "sodk": ("Konferenz der kantonalen Sozialdirektorinnen und Sozialdirektoren",
             "Conférence des directrices et directeurs cantonaux des affaires "
             "sociales", "conference"),
    "endk": ("Konferenz kantonaler Energiedirektoren",
             "Conférence des directeurs cantonaux de l'énergie", "conference"),
    "fdk": ("Konferenz der kantonalen Finanzdirektorinnen und Finanzdirektoren",
            "Conférence des directrices et directeurs cantonaux des finances",
            "conference"),
    "edk": ("Schweizerische Konferenz der kantonalen Erziehungsdirektoren",
            "Conférence suisse des directeurs cantonaux de l'instruction publique",
            "conference"),
    "bpuk": ("Schweizerische Bau-, Planungs- und Umweltdirektoren-Konferenz",
             "Conférence suisse des directeurs cantonaux des travaux publics, de "
             "l'aménagement du territoire et de l'environnement", "conference"),
}  # fmt: skip
SUCCESSORS = {"cvp": "mitte", "bdp": "mitte", "lps": "fdp"}
ACTOR_COLUMNS = [f"p-{code}" for code in ACTORS]

# C's row labels -> B's actor code. MCR (Mouvement Citoyens Romand) is the
# federal name of the MCG; CSP is the CSP independent of the CVP (B's `ucsp`).
C_PARTIES = {
    "FDP": "fdp", "CVP": "cvp", "Mitte": "mitte", "SP": "sps", "SVP": "svp",
    "EVP": "evp", "GLP": "glp", "BDP": "bdp", "PdA": "pda", "GPS": "gps",
    "Grüne": "gps", "GRÜNE": "gps", "EDU": "edu", "Lega": "lega", "CSP": "ucsp",
    "SD": "sd", "FPS": "fps", "LPS": "lps", "MCR": "mcg",
}  # fmt: skip
# C's cell values -> B's codes. Numbers up to 2011, words from 2012. Blank,
# '-', '*' and '•' are C's empty-cell markers and translate to nothing. The
# 2010 tie-break 552.3 is coded 1/2 for initiative/counter-proposal in C (its
# footnote 4) and 9/8 in B; it is deliberately not special-cased, so it shows
# up as a disagreement, as in sub-step 1.
C_VALUES: dict[object, str] = {
    1: "1", 2: "2", 3: "3", 4: "4", 5: "5",
    "ja": "1", "nein": "2", "leer": "4", "freigabe": "5", "stimmfreigabe": "5",
    "gegenentwurf": "8", "volksinitiative": "9",
}  # fmt: skip
C_EMPTY = frozenset({"-", "*", "•"})

# ---------------------------------------------------------------- download ----


def _record(
    manifest: Manifest, path: Path, *, name: str, url: str, **extra: Any
) -> None:
    """Record a file; `fetched_at` is the file's mtime, true also for a cache hit."""
    manifest.record(name=name, url=url, path=path, **extra)
    entry = manifest.entries[-1]
    if entry["url"] == url:
        mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        entry["fetched_at"] = mtime.isoformat(timespec="seconds")


def _get(url: str, name: str, *, force: bool) -> Path:
    path = fetch(url, RAW_DIR / name, force=force, headers=HEADERS)
    assert path is not None
    return path


def download_b(manifest: Manifest, *, force: bool = False) -> Path:
    path = _get(B_URL, "swissvotes_dataset.csv", force=force)
    _record(manifest, path, name="B_swissvotes", url=B_URL, role="B",
            licence=LICENCE_B)  # fmt: skip
    return path


def download_c(manifest: Manifest, *, force: bool = False) -> Path:
    path = _get(C_URL, f"bfs_t17030104_{C_ASSET_ID}.xlsx", force=force)
    _record(manifest, path, name="C_bfs_recommendations", url=C_URL, role="C",
            licence=LICENCE_C, asset_id=C_ASSET_ID,
            last_change=c_last_change(path))  # fmt: skip
    return path


def download_ckan(manifest: Manifest, *, force: bool = False) -> Path | None:
    """CKAN's record of A's files, or None if CKAN refuses (403 in sub-step 1)."""
    import requests

    try:
        path = _get(CKAN_URL, "ckan_package_show.json", force=force)
    except requests.RequestException as e:
        manifest.note("ckan_error", f"{type(e).__name__}: {e}")
        return None
    _record(manifest, path, name="A_ckan_package", url=CKAN_URL, role="A-index")
    return path


def download_a(
    days: list[date], manifest: Manifest, *, licences: dict[date, str], force: bool
) -> dict[date, Path]:
    out = {}
    for day in days:
        ymd = day.strftime("%Y%m%d")
        url = A_URL.format(ymd=ymd)
        path = _get(url, f"a/sd-t-17-02-{ymd}-eidgAbstimmung.json", force=force)
        _record(manifest, path, name=f"A_{ymd}", url=url, role="A",
                licence=licences.get(day, LICENCE_A))  # fmt: skip
        out[day] = path
    return out


# ------------------------------------------------------------------- parse ----


def load_b(path: Path) -> pd.DataFrame:
    """B as strings (anr stays `631`, `552.1`), with a parsed `date` column."""
    df = pd.read_csv(
        path, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False
    )
    df["anr"] = df["anr"].str.strip()
    df["date"] = pd.to_datetime(df["datum"], format="%d.%m.%Y").dt.date
    return df


def b_in_window(b: pd.DataFrame) -> pd.DataFrame:
    """Drop announced votes after VOTES_UNTIL and everything before 2000."""
    keep = (b["date"] >= VOTES_FROM) & (b["date"] <= VOTES_UNTIL)
    return b[keep].reset_index(drop=True)


def ckan_days(path: Path) -> tuple[dict[date, str], dict[date, str]]:
    """Voting day -> CKAN download URL, and voting day -> resource licence."""
    resources = json.loads(path.read_text(encoding="utf-8"))["result"]["resources"]
    urls, licences = {}, {}
    for r in resources:
        name = r["name"]["de"] if isinstance(r["name"], dict) else r["name"]
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", name)
        assert m, f"no date in CKAN resource name {name!r}"
        day = date(int(m[3]), int(m[2]), int(m[1]))
        assert day not in urls, f"two CKAN resources for {day}"
        urls[day] = r.get("download_url") or r["url"]
        licences[day] = r.get("license") or r.get("rights") or ""
    return urls, licences


def _title(vorlage: dict, lang: str) -> str:
    return next(t["text"] for t in vorlage["vorlagenTitel"] if t["langKey"] == lang)


def _anr(bfs_id: int) -> str:
    """6310 -> '631', 5521 -> '552.1'."""
    whole, tenth = divmod(int(bfs_id), 10)
    return str(whole) if tenth == 0 else f"{whole}.{tenth}"


def parse_a(files: dict[date, Path]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """A's proposals (one row each) and their results (national + 26 cantons)."""
    votes, results = [], []
    for day, path in sorted(files.items()):
        payload = json.loads(path.read_text(encoding="utf-8"))
        abstimmtag = datetime.strptime(payload["abstimmtag"], "%Y%m%d").date()
        assert abstimmtag == day, f"{path.name}: abstimmtag {abstimmtag} != {day}"
        for v in payload["schweiz"]["vorlagen"]:
            vote_id = _anr(v["vorlagenId"])
            st = v["staende"]
            votes.append(
                {
                    "vote_id": vote_id,
                    "bfs_id": int(v["vorlagenId"]),
                    "date": abstimmtag,
                    "title_de": _title(v, "de"),
                    "title_fr": _title(v, "fr"),
                    "a_type_id": int(v["vorlagenArtId"]),
                    "double_majority": bool(v["doppeltesMehr"]),
                    "provisional": bool(v["provisorisch"]),
                    "a_accepted": v["vorlageAngenommen"],
                    "source_url": A_URL.format(ymd=day.strftime("%Y%m%d")),
                }
            )
            res = v["resultat"]
            results.append(
                _result(vote_id, "national", "CH", res)
                | {
                    "accepted": v["vorlageAngenommen"],
                    "cantons_yes": _cantons(st, "ja"),
                    "cantons_no": _cantons(st, "nein"),
                }
            )
            for k in v["kantone"]:
                number = int(k["geoLevelnummer"])
                code, name = CANTONS[number]
                assert k["geoLevelname"] == name, (
                    f"{vote_id}: canton {number} is {k['geoLevelname']!r}, "
                    f"expected {name!r}"
                )
                row = _result(vote_id, "canton", code, k["resultat"])
                # A gives no per-canton outcome: a canton accepts on a yes
                # majority. For a tie-break, the initiative is preferred.
                yes, no = row["yes_votes"], row["no_votes"]
                row["accepted"] = None if yes is None or no is None else yes > no
                results.append(row | {"cantons_yes": None, "cantons_no": None})
    return pd.DataFrame(votes), pd.DataFrame(results)


def _cantons(st: dict, side: str) -> float | None:
    whole, half = st.get(f"{side}StaendeGanz"), st.get(f"{side}StaendeHalb")
    if whole is None or half is None:
        return None
    return whole + half / 2


def _result(vote_id: str, level: str, unit: str, res: dict) -> dict:
    return {
        "vote_id": vote_id,
        "level": level,
        "unit": unit,
        "eligible": res.get("anzahlStimmberechtigte"),
        "ballots": res.get("eingelegteStimmzettel"),
        "yes_votes": res.get("jaStimmenAbsolut"),
        "no_votes": res.get("neinStimmenAbsolut"),
        "yes_share": res.get("jaStimmenInProzent"),
        "turnout": res.get("stimmbeteiligungInProzent"),
    }


def c_last_change(path: Path) -> str | None:
    """The newest year sheet's 'Letzte Änderung' footer."""
    wb = load_workbook(path, read_only=True, data_only=True)
    newest = max((s for s in wb.sheetnames if s.isdigit()), key=int)
    for row in wb[newest].iter_rows(values_only=True):
        cell = row[0]
        if isinstance(cell, str) and re.match(r"(Letzte Änderung|Geändert am)", cell):
            return cell.strip()
    return None


def parse_c(path: Path) -> pd.DataFrame:
    """C as long cells: year, vote_id, actor_code, raw value, B-translated code.

    Every party row x vote column of the 2000..VOTES_UNTIL sheets is a cell,
    blank ones included. Up to 2020 the columns are `Nr. <anr>`, from 2021
    `Nr. <anr x 10>`.
    """
    wb = load_workbook(path, read_only=True, data_only=True)
    cells = []
    for year in range(VOTES_FROM.year, VOTES_UNTIL.year + 1):
        rows = list(wb[str(year)].iter_rows(values_only=True))
        header = next(
            i
            for i, r in enumerate(rows)
            if any(isinstance(c, str) and c.strip().startswith("Nr.") for c in r[1:])
        )
        columns = {}
        for j, cell in enumerate(rows[header]):
            m = (
                re.match(r"Nr\.\s*([\d.]+)", cell.strip())
                if isinstance(cell, str)
                else None
            )
            if m:
                columns[j] = _anr(int(m[1])) if year >= 2021 else m[1]
        for row in rows[header + 1 :]:
            if not isinstance(row[0], str):
                continue
            label = re.sub(r"\s*(\d\)|\*)\s*$", "", row[0].strip())
            if label not in C_PARTIES:
                continue
            for j, vote_id in columns.items():
                raw = row[j]
                key = raw.strip().lower() if isinstance(raw, str) else raw
                if raw is not None and not (
                    isinstance(raw, str) and raw.strip() in C_EMPTY
                ):
                    assert key in C_VALUES, f"C {year} {vote_id} {label}: {raw!r}"
                cells.append(
                    {
                        "year": year,
                        "vote_id": vote_id,
                        "actor_code": C_PARTIES[label],
                        "c_raw": raw,
                        "c_code": C_VALUES.get(key),
                    }
                )
    return pd.DataFrame(cells)


# --------------------------------------------------------------- normalise ----


def parent_vote_id(vote_id: str) -> str | None:
    """`552.2` and `552.3` hang off `552.1`; everything else has no parent."""
    whole, _, sub = vote_id.partition(".")
    return f"{whole}.1" if sub and sub != "1" else None


def votes_table(a_votes: pd.DataFrame) -> pd.DataFrame:
    out = a_votes.copy()
    out["type"] = out["a_type_id"].map(A_TYPES)
    assert out["type"].notna().all(), set(out.loc[out["type"].isna(), "a_type_id"])
    out["parent_vote_id"] = out["vote_id"].map(parent_vote_id)
    cols = [
        "vote_id",
        "bfs_id",
        "date",
        "title_de",
        "title_fr",
        "type",
        "parent_vote_id",
        "double_majority",
        "provisional",
        "source_url",
    ]
    return out[cols].sort_values("bfs_id").reset_index(drop=True)


def actors_table() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "actor_code": code,
                "name_de": de,
                "name_fr": fr,
                "kind": kind,
                "wikidata_qid": None,  # filled by entity linking, never guessed
                "successor_code": SUCCESSORS.get(code),
            }
            for code, (de, fr, kind) in ACTORS.items()
        ]
    )


def recommendations_table(b: pd.DataFrame) -> pd.DataFrame:
    """B's 46 actor columns, long. 9999 gives no row.

    An empty cell is not one of B's codes (see the checks); it is stored as
    `unknown` with `raw_code` '' so it stays distinguishable from `.`.
    """
    long = b.melt(id_vars="anr", value_vars=ACTOR_COLUMNS, var_name="col",
                  value_name="raw_code")  # fmt: skip
    long = long[long["raw_code"] != NOT_EXISTING]
    long["actor_code"] = long["col"].str.removeprefix("p-")
    long["recommendation"] = long["raw_code"].map(RECOMMENDATION).fillna("unknown")
    long["source"] = "swissvotes"
    out = long.rename(columns={"anr": "vote_id"})
    cols = ["vote_id", "actor_code", "recommendation", "raw_code", "source"]
    return out[cols].reset_index(drop=True)


def results_table(a_results: pd.DataFrame) -> pd.DataFrame:
    return a_results.reset_index(drop=True)
