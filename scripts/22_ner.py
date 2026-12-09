"""Entities in the 2021 vote-filtered articles, linked to Wikidata (docs/ner_spec.md).

    .venv/bin/python -u scripts/22_ner.py PHASE

Phases, in order: slice, gate, full, link, roles, store, checks, report.
Each reads what the previous ones left in data/interim/ner/state.json and
the caches next to it; every model call is cached, so a phase can be rerun.

- slice: the 2021 articles from Supabase (`article_votes`, `articles`,
  `votes`), the corpus Parquet files checked against the pull manifest, and
  the fixed slice (seed 0): 100 German and 100 French articles, stratified by
  outlet.
- gate: the candidates in spec order on the slice, against Haiku (criteria
  1-4 per language); the first that passes is chosen.
- full: tagging of all articles with the chosen model.
- link: names inside an article, then Wikidata linking (both languages).
- roles: one call per article, a participant / third_party label per entity.
- store: Supabase `entities`, `article_entities`, `vote_entities` (no text),
  read back and compared; `actors.wikidata_qid` filled where linking found it.
- checks, report: the spec's checks, then data/out/ner.json.

No article text is printed or written outside data/interim/ner/.
Budget: a hard $20 cap over every model call of the run (mediapos.entity_run).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from datetime import UTC, datetime

import pandas as pd
import pyarrow.parquet as pq

from mediapos import entity_run as er
from mediapos.actors import key
from mediapos.config import DATA_OUT, REPO_ROOT
from mediapos.linking import fits
from mediapos.remote_inputs import client

STATE = er.WORK / "state.json"
OUT = DATA_OUT / "ner.json"
PARQUET_DIR = REPO_ROOT / "data" / "corpus" / "parquet"
PULL_MANIFEST = DATA_OUT / "continuous_pull_manifest.json"
ARTICLES = er.WORK / "articles.parquet"  # ids and metadata, no text
YEAR = "2021"
PAGE = 1_000
MIGRATION = "supabase/migrations/20261205120000_entities.sql"
# Recommendation codes that state a side, so that (a) holds. 'free'
# (Stimmfreigabe) is stored but does not make a participant: it states no side.
SIDE = {"yes", "no", "blank", "prefer_counter", "prefer_initiative"}
# Party abbreviations per language, used only by the cross-lingual check
# (which actor keys to look at). Not used by the linking.
PARTY_FORMS = {
    "svp": (["svp", "schweizerische volkspartei"], ["udc", "union démocratique du centre"]),
    "sps": (["sp", "sozialdemokratische partei", "sp schweiz"], ["ps", "parti socialiste", "ps suisse"]),
    "fdp": (["fdp", "freisinnige", "fdp.die liberalen"], ["plr", "parti libéral-radical", "plr.les libéraux-radicaux"]),
    "mitte": (["mitte", "die mitte"], ["centre", "le centre"]),
    "gps": (["grüne", "die grünen", "grüne schweiz"], ["verts", "les verts", "vert-e-s"]),
    "glp": (["glp", "grünliberale"], ["pvl", "vert'libéraux", "verts libéraux"]),
    "evp": (["evp"], ["pev"]),
    "edu": (["edu"], ["udf"]),
    "pda": (["pda", "partei der arbeit"], ["pst", "pop"]),
    "cvp": (["cvp"], ["pdc"]),
    "bdp": (["bdp"], ["pbd"]),
}  # fmt: skip
INTERPRETATIONS = [
    "Gate criterion 1: a piece is well-formed when the first response for it is "
    "finished and every tag opens, closes and is not nested (no stray tag markup).",
    "Gate criterion 2: lost characters are those still untagged after alignment and "
    "re-tagging at depth 2 (`missing_chars`), over all characters of the slice.",
    "Gate criterion 3: micro F1 over articles of the per-article sets of normalised "
    "tagged strings (mediapos.actors.key), both types, repeats filled in excluded; "
    "the reference is Haiku.",
    "Gate criterion 4 (fixed before any result): kappa on the role is measured on the "
    "candidate model's entity list (after its own linking), which both the candidate "
    "and Haiku label, so a linking gap does not mix with a role gap.",
    "Haiku as reference: thinking disabled, effort low (user decision); the Anthropic API of Haiku 5.5 takes no temperature, so its default sampling is used.",
    "Recommendation (5a): 'yes', 'no', 'blank' and 'prefer_*' state a side and make a "
    "participant; 'free' (Stimmfreigabe) is stored but states no side, so it does not.",
    "Generic bodies (Parlament, Regierungsrat, Grand Conseil, ...) are not linked, as "
    "on A-631; they stay one unlinked entity per spelling. The A-631 per-article "
    "resolution of vague names was not run: the spec lists rule, model, rename.",
    "Unlinked entities enter Supabase under a hashed id ('x:' + 12 hex), never under "
    "their spelling: surface strings stay in data/interim/ner/.",
    "actors.wikidata_qid: for each actor, its names are searched on Wikidata (de, fr); "
    "per query the first hit that linking assigned to a mention and that fits an "
    "organisation is kept; filled only when every query that found one agrees.",
    "actors.wikidata_qid, added after the first store (a collision the rule did not "
    "foresee, kvp and cvp both finding Q659461): a QID found for several actors is "
    "given to none of them.",
]
LIMITS = [
    "No measured precision or recall: no hand-labelled sample, by decision. The gate "
    "measures agreement with Haiku, which was itself never measured.",
    "Linking errors are not measured; the link rate says how much is linked, not how "
    "much is linked correctly.",
    "The participant / third-party role is a model judgment, checked only against "
    "Haiku and against the Swissvotes recommendations, not against hand labels.",
    "Copies of one text in several outlets (Tamedia, print/online) count once per "
    "outlet; nothing is de-duplicated.",
    "The article set inherits the vote filter's limits (recall 0.849 on one German "
    "vote, paired proposals undercounted: here Trinkwasser and Pestizide).",
    "One year, 13 proposals: the graph covers 2021 only, and its actors are those of "
    "these campaigns.",
]


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    STATE.write_text(json.dumps(er.nan_to_none(state), indent=2, ensure_ascii=False) + "\n")


def read_all(sb, table: str, columns: str, **filters) -> list[dict]:
    rows, start = [], 0
    while True:
        q = sb.table(table).select(columns)
        for col, (op, value) in filters.items():
            q = getattr(q, op)(col, value)
        page = q.order(columns.split(",")[0]).range(start, start + PAGE - 1).execute().data
        rows += page
        if len(page) < PAGE:
            return rows
        start += PAGE


def git_commit() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                          cwd=REPO_ROOT).stdout.strip()  # fmt: skip


def article_meta() -> pd.DataFrame:
    sb = client()
    av = pd.DataFrame(read_all(sb, "article_votes", "article_id,vote_id,voting_day",
                               voting_day=("gte", f"{YEAR}-01-01")))  # fmt: skip
    av = av[av["voting_day"] <= f"{YEAR}-12-31"]
    if av["article_id"].duplicated().any():
        raise SystemExit("an article is mapped to several 2021 proposals")
    arts = []
    ids = av["article_id"].tolist()
    for k in range(0, len(ids), 200):
        arts += sb.table("articles").select("article_id,medium_code,local_date,language,quarter") \
            .in_("article_id", ids[k : k + 200]).execute().data  # fmt: skip
    votes = pd.DataFrame(read_all(sb, "votes", "vote_id,title_de,title_fr,date"))
    meta = (av.merge(pd.DataFrame(arts), on="article_id", how="left")
              .merge(votes, on="vote_id", how="left")
              .rename(columns={"article_id": "id"}))  # fmt: skip
    if meta["quarter"].isna().any() or meta["title_de"].isna().any():
        raise SystemExit("article or vote metadata missing in Supabase")
    return meta.sort_values("id").reset_index(drop=True)


def load_texts(meta: pd.DataFrame, check: bool = True) -> tuple[pd.DataFrame, dict]:
    """Head, subhead and body from the quarterly Parquet files, sha256-checked."""
    manifest = json.loads(PULL_MANIFEST.read_text())["quarters"]
    frames, checked = [], {}
    for quarter, g in meta.groupby("quarter"):
        path = PARQUET_DIR / f"{quarter}.parquet"
        if check:
            digest = er.sha256_file(path)
            if digest != manifest[quarter]["parquet_sha256"]:
                raise SystemExit(f"{quarter}: parquet sha256 differs from the pull manifest")
            checked[quarter] = digest
        t = pq.read_table(path, columns=["id", "head", "subhead", "body"],
                          filters=[("id", "in", g["id"].tolist())]).to_pandas()  # fmt: skip
        frames.append(t.drop_duplicates("id"))
    text = pd.concat(frames, ignore_index=True)
    parts = text[["head", "subhead", "body"]].fillna("")
    text["text"] = [
        "\n\n".join(p.strip() for p in row if p and p.strip())
        for row in parts.itertuples(index=False)
    ]
    out = meta.merge(text[["id", "text"]], on="id", how="left")
    if out["text"].isna().any():
        raise SystemExit(f"{out['text'].isna().sum()} articles without text in the corpus")
    return out, checked


def draw_slice(meta: pd.DataFrame) -> list[str]:
    """Per language, 100 articles stratified by outlet (largest remainder), seed 0."""
    ids = []
    for lang in ("de", "fr"):
        m = meta[meta["language"] == lang]
        share = m["medium_code"].value_counts().sort_index() / len(m) * er.SLICE_PER_LANGUAGE
        n = share.astype(int)
        rest = (share - n).sort_values(ascending=False, kind="stable")
        n[rest.index[: er.SLICE_PER_LANGUAGE - n.sum()]] += 1
        for code, k in n.items():
            pool = m[m["medium_code"] == code].sort_values("id")
            ids += pool.sample(n=int(k), random_state=er.SEED)["id"].tolist()
    return sorted(ids)


# ------------------------------------------------------------------ phases --


def phase_slice(state: dict) -> None:
    meta = article_meta()
    frame, checked = load_texts(meta)
    meta.to_parquet(ARTICLES, index=False)
    ids = draw_slice(meta)
    by_lang = frame.groupby("language")["text"].agg(lambda t: t.str.len().mean()).round(0)
    state["input"] = {
        "articles": len(meta),
        "by_language": meta["language"].value_counts().to_dict(),
        "by_vote": meta["vote_id"].value_counts().sort_index().to_dict(),
        "outlets": int(meta["medium_code"].nunique()),
        "chars": int(frame["text"].str.len().sum()),
        "mean_chars": by_lang.to_dict(),
        "max_chars": int(frame["text"].str.len().max()),
        "published": [str(meta["local_date"].min()), str(meta["local_date"].max())],
        "parquet_sha256_checked": checked,
        "pull_manifest": str(PULL_MANIFEST.relative_to(REPO_ROOT)),
    }
    state["slice"] = {"seed": er.SEED, "ids": ids,
                      "by_language": meta[meta["id"].isin(ids)]["language"].value_counts().to_dict()}  # fmt: skip
    state["prompts"] = er.PROMPT_SHAS
    save_state(state)
    print(json.dumps({k: v for k, v in state["input"].items() if k != "parquet_sha256_checked"}))
    print(f"slice: {state['slice']['by_language']}")


async def link_and_roles(model, frame, tagged, budget, label) -> dict:
    """Mentions -> actors -> links -> entities, then role labels by `model`."""
    mentions = er.tag_mentions(frame, tagged, model.name)
    actor_mentions = er.actors_bilingual(mentions)
    texts = dict(zip(frame["id"], frame["text"], strict=True))
    wd = er.BilingualWikidata()
    links, summary = await er.link(actor_mentions, texts, wd, model, budget)
    linked = er.merge_entities(actor_mentions, links)
    inputs = er.role_inputs(linked, summary)
    return {"mentions": mentions, "linked": linked, "links": links, "summary": summary,
            "inputs": inputs, "texts": texts, "label": label}  # fmt: skip


async def gate_one(cand: str, frame: pd.DataFrame, budget: er.Budget, ref) -> dict:
    model = er.Model(cand, budget)
    try:
        await er.tag_all(model, frame, er.Progress(f"gate tag {cand}", len(frame), budget))
        tagged = er.tag_results(cand)
        quality = {lang: er.tag_quality([tagged[i] for i in g["id"]])
                   for lang, g in frame.groupby("language")}  # fmt: skip
        ref_tags = er.tag_results(er.REFERENCE)
        sets_c = er.entity_sets(er.tag_mentions(frame, tagged, cand))
        sets_r = er.entity_sets(er.tag_mentions(frame, ref_tags, er.REFERENCE))
        f1 = {lang: er.set_f1(sets_c, sets_r, g["id"].tolist()) for lang, g in frame.groupby("language")}
        out = await link_and_roles(model, frame, tagged, budget, "gate")
        p = er.Progress(f"gate roles {cand}", len(frame), budget)
        roles_c = await er.roles(model, out["inputs"], frame, out["texts"], p)
        p = er.Progress(f"gate roles {er.REFERENCE} on {cand} list", len(frame), budget)
        roles_r = await er.roles(ref, out["inputs"], frame, out["texts"], p)
    finally:
        await model.close()
    pair = roles_c.merge(roles_r, on=["id", "entity"], suffixes=("_c", "_r"))
    pair = pair.merge(frame[["id", "language"]], on="id")
    kappa = {}
    for lang, g in pair.groupby("language"):
        both = g.dropna(subset=["role_c", "role_r"])
        kappa[lang] = {
            "kappa": er.cohen_kappa(both["role_c"].tolist(), both["role_r"].tolist()),
            "pairs": len(both),
            "pairs_unanswered": int(len(g) - len(both)),
            "agreement": float((both["role_c"] == both["role_r"]).mean()) if len(both) else None,
            "participant_share_candidate": float((both["role_c"] == "participant").mean()) if len(both) else None,
            "participant_share_reference": float((both["role_r"] == "participant").mean()) if len(both) else None,
        }  # fmt: skip
    criteria = {}
    for lang in ("de", "fr"):
        q = quality[lang]
        criteria[lang] = {
            "1_wellformed_pieces": {"value": q["share_pieces_wellformed"], "bar": ">= 0.99",
                                    "pass": q["share_pieces_wellformed"] >= 0.99},
            "2_chars_lost": {"value": q["share_chars_lost"], "bar": "<= 0.01",
                             "pass": q["share_chars_lost"] <= 0.01},
            "3_entity_f1_vs_haiku": {"value": f1[lang]["f1"], "bar": ">= 0.80",
                                     "pass": f1[lang]["f1"] >= 0.80},
            "4_role_kappa_vs_haiku": {"value": kappa[lang]["kappa"], "bar": ">= 0.60",
                                      "pass": kappa[lang]["kappa"] >= 0.60},
        }  # fmt: skip
    passed = all(c["pass"] for lang in criteria.values() for c in lang.values())
    cost_tag = sum(q["cost_usd"] for q in quality.values())
    calls = [r for r in model.rows.values()]
    cost_all = sum(r["cost"] for r in calls)
    return {
        "model": cand,
        "pass": passed,
        "criteria": criteria,
        "tagging": quality,
        "entity_f1": f1,
        "role_kappa": kappa,
        "slice_cost_usd": {"tagging": cost_tag, "link_and_roles": cost_all - cost_tag},
        "slice_chars": int(frame["text"].str.len().sum()),
    }


async def phase_gate(state: dict) -> None:
    meta = pd.read_parquet(ARTICLES)
    frame, _ = load_texts(meta[meta["id"].isin(state["slice"]["ids"])], check=False)
    budget = er.Budget(er.BUDGET_USD, er.spent_so_far())
    ref = er.Model(er.REFERENCE, budget)
    try:
        await er.tag_all(ref, frame, er.Progress(f"gate tag {er.REFERENCE}", len(frame), budget))
        results = []
        for cand in er.CANDIDATES:
            if cand == er.REFERENCE:
                results.append({"model": cand, "pass": None,
                                "note": "the reference cannot be gated against itself; decision returns to the user"})  # fmt: skip
                break
            r = await gate_one(cand, frame, budget, ref)
            results.append(r)
            print(json.dumps(er.nan_to_none({"model": cand, "pass": r["pass"], "criteria": r["criteria"]}), indent=1))
            if r["pass"]:
                break
    finally:
        await ref.close()
    chosen = next((r["model"] for r in results if r.get("pass")), None)
    total_chars = state["input"]["chars"]
    projection = None
    if chosen:
        r = next(x for x in results if x["model"] == chosen)
        scale = total_chars / r["slice_chars"]
        projection = {
            "tagging_usd": r["slice_cost_usd"]["tagging"] * scale,
            "link_and_roles_usd": r["slice_cost_usd"]["link_and_roles"] * scale,
            "method": "slice cost x (all characters / slice characters)",
        }
        projection["total_usd"] = projection["tagging_usd"] + projection["link_and_roles_usd"]
    state["gate"] = {"at": datetime.now(UTC).isoformat(timespec="seconds"),
                     "results": results, "chosen": chosen, "projection": projection,
                     "spent_after_gate_usd": budget.spent}  # fmt: skip
    save_state(state)
    print(json.dumps(er.nan_to_none({"chosen": chosen, "projection": projection,
                                     "spent_usd": budget.spent}), indent=1))  # fmt: skip
    if not chosen:
        raise SystemExit("no candidate passes the gate: no full run; the decision returns to the user")


def chosen_model(state: dict) -> str:
    chosen = state.get("gate", {}).get("chosen")
    if not chosen:
        raise SystemExit("no model chosen by the gate")
    return chosen


async def phase_full(state: dict) -> None:
    name = chosen_model(state)
    meta = pd.read_parquet(ARTICLES)
    frame, _ = load_texts(meta, check=False)
    budget = er.Budget(er.BUDGET_USD, er.spent_so_far())
    model = er.Model(name, budget)
    t0 = time.monotonic()
    try:
        await er.tag_all(model, frame, er.Progress("full tag", len(frame), budget))
    finally:
        await model.close()
    tagged = er.tag_results(name)
    results = [tagged[i] for i in frame["id"]]
    state["full"] = {
        "model": name,
        "tag_sha": er.TAG_SHA,
        "quality": {lang: er.tag_quality([tagged[i] for i in g["id"]])
                    for lang, g in frame.groupby("language")},  # fmt: skip
        "failed": [r["id"] for r in results if "error" in r],
        "seconds_this_run": round(time.monotonic() - t0),
        "spent_usd": budget.spent,
    }
    save_state(state)
    print(json.dumps(er.nan_to_none(state["full"]["quality"]), indent=1))
    if state["full"]["failed"]:
        raise SystemExit(f"{len(state['full']['failed'])} articles failed")


async def phase_link(state: dict) -> None:
    name = chosen_model(state)
    meta = pd.read_parquet(ARTICLES)
    frame, _ = load_texts(meta, check=False)
    budget = er.Budget(er.BUDGET_USD, er.spent_so_far())
    model = er.Model(name, budget)
    t0 = time.monotonic()
    try:
        out = await link_and_roles(model, frame, er.tag_results(name), budget, "full")
    finally:
        await model.close()
    out["mentions"].to_parquet(er.WORK / "mentions.parquet", index=False)
    out["linked"].to_parquet(er.WORK / "mentions_linked.parquet", index=False)
    out["links"].to_parquet(er.WORK / "links.parquet", index=False)
    (er.WORK / "summary.json").write_text(json.dumps(out["summary"], ensure_ascii=False))
    (er.WORK / "role_inputs.json").write_text(json.dumps(out["inputs"], ensure_ascii=False))
    lk = out["linked"]
    state["link"] = {
        "mentions": len(lk),
        "actors": int(lk["actor"].nunique()),
        "entities": int(lk["entity"].nunique()),
        "methods": out["links"]["method"].value_counts().to_dict(),
        "seconds_this_run": round(time.monotonic() - t0),
        "spent_usd": budget.spent,
    }
    save_state(state)
    print(json.dumps(state["link"], indent=1))


async def phase_roles(state: dict) -> None:
    name = chosen_model(state)
    meta = pd.read_parquet(ARTICLES)
    frame, _ = load_texts(meta, check=False)
    inputs = {k: [tuple(x) for x in v] for k, v in
              json.loads((er.WORK / "role_inputs.json").read_text()).items()}  # fmt: skip
    budget = er.Budget(er.BUDGET_USD, er.spent_so_far())
    model = er.Model(name, budget)
    t0 = time.monotonic()
    try:
        texts = dict(zip(frame["id"], frame["text"], strict=True))
        roles = await er.roles(model, inputs, frame, texts, er.Progress("roles", len(frame), budget))
    finally:
        await model.close()
    roles.to_parquet(er.WORK / "roles.parquet", index=False)
    state["roles"] = {
        "pairs": len(roles),
        "unanswered": int(roles["role"].isna().sum()),
        "labels": roles["role"].value_counts().to_dict(),
        "seconds_this_run": round(time.monotonic() - t0),
        "spent_usd": budget.spent,
    }
    save_state(state)
    print(json.dumps(state["roles"], indent=1))


# ------------------------------------------------------------------ tables --


def hashed(entity: str) -> str:
    return entity if entity.startswith("Q") else "x:" + er.sha(entity)


def fill_actor_qids(sb, linked_qids: set[str], summary: dict, wd: er.BilingualWikidata) -> pd.DataFrame:
    """actors.wikidata_qid from what linking found; never a guess (INTERPRETATIONS)."""
    actors = pd.DataFrame(read_all(sb, "actors", "actor_code,name_de,name_fr,kind,wikidata_qid"))
    rows = []
    for a in actors.itertuples():
        queries = []
        for name, lang in ((a.name_de, "de"), (a.name_fr, "fr")):
            queries.append((name, lang))
            inner = name[name.find("(") + 1 : name.rfind(")")] if "(" in name else None
            if inner:
                queries.append((inner, lang))
                queries.append((name[: name.find("(")].strip(), lang))
        hits = {}
        for q, lang in dict.fromkeys(queries):
            ids = wd.search(q.casefold(), language=lang)
            pick = next((x for x in ids if x in linked_qids and x in summary
                         and fits("organization", summary[x])), None)  # fmt: skip
            if pick:
                hits[f"{lang}:{q}"] = pick
        found = set(hits.values())
        qid = found.pop() if len(found) == 1 else None
        rows.append({"actor_code": a.actor_code, "kind": a.kind, "qid": qid,
                     "status": "found" if qid else ("conflict" if len(set(hits.values())) > 1 else "not found"),
                     "hits": json.dumps(hits, ensure_ascii=False), "previous": a.wikidata_qid})  # fmt: skip
    out = pd.DataFrame(rows)
    # A QID found for several actors (kvp and cvp both find the PDC) belongs to none
    # of them: one QID must map to one actor code.
    shared = out["qid"].dropna().duplicated(keep=False)
    shared_idx = shared[shared].index
    out.loc[shared_idx, "status"] = "shared"
    out.loc[shared_idx, "qid"] = None
    return out


def build_tables(state: dict, actor_qids: pd.DataFrame, recs: pd.DataFrame) -> dict[str, pd.DataFrame]:
    meta = pd.read_parquet(ARTICLES)
    lk = pd.read_parquet(er.WORK / "mentions_linked.parquet")
    roles = pd.read_parquet(er.WORK / "roles.parquet")
    summary = json.loads((er.WORK / "summary.json").read_text())
    qid_to_code = dict(zip(actor_qids.dropna(subset=["qid"])["qid"],
                           actor_qids.dropna(subset=["qid"])["actor_code"], strict=True))  # fmt: skip

    ents = lk.groupby("entity").agg(
        type=("actor", lambda a: "person" if a.iloc[0][0] == "P" else "organization"),
        qid=("qid", "first"),
        mentions=("entity", "size"),
        articles=("id", "nunique"),
    ).reset_index()
    ents["entity_id"] = ents["entity"].map(hashed)
    if ents["entity_id"].duplicated().any():
        raise SystemExit("hashed entity ids collide")
    s = ents["qid"].map(lambda q: summary.get(q, {}) if isinstance(q, str) else {})
    ents["label_de"] = s.map(lambda x: x.get("label_de"))
    ents["label_fr"] = s.map(lambda x: x.get("label_fr"))
    ents["actor_code"] = ents["qid"].map(qid_to_code)
    ents["party_qids"] = [x.get("party_qids") or None if t == "person" else None
                          for x, t in zip(s, ents["type"], strict=True)]  # fmt: skip

    ae = lk.groupby(["id", "entity"]).size().rename("mentions").reset_index()
    ae = ae.merge(roles, on=["id", "entity"], how="left")
    ae = ae.merge(meta[["id", "vote_id", "language"]], on="id")
    ae["entity_id"] = ae["entity"].map(hashed)

    rec = recs.set_index(["vote_id", "actor_code"])["recommendation"].to_dict()
    ve = ae.groupby(["vote_id", "entity"]).agg(
        articles=("id", "nunique"),
        mentions=("mentions", "sum"),
        participant_articles=("role", lambda r: int((r == "participant").sum())),
    ).reset_index()
    ve["participant_share"] = ve["participant_articles"] / ve["articles"]
    ve = ve.merge(ents[["entity", "entity_id", "type", "actor_code", "party_qids"]], on="entity")

    def recommendation(vote: str, code) -> str:
        if not isinstance(code, str):
            return "none"
        r = rec.get((vote, code), "unknown")
        return r if r in SIDE | {"free"} else "none"

    ve["recommendation"] = [recommendation(v, c) for v, c in zip(ve["vote_id"], ve["actor_code"], strict=True)]
    def party_recommendation(vote: str, parties, kind: str) -> str | None:
        if kind != "person" or parties is None or isinstance(parties, float):
            return None
        found = [f"{qid_to_code[q]}:{recommendation(vote, qid_to_code[q])}"
                 for q in list(parties) if q in qid_to_code]  # fmt: skip
        return ",".join(found) or None

    ve["party_recommendation"] = [
        party_recommendation(v, ps, k)
        for v, ps, k in zip(ve["vote_id"], ve["party_qids"], ve["type"], strict=True)
    ]
    ve["by_recommendation"] = ve["recommendation"].isin(SIDE)
    ve["label"] = (ve["by_recommendation"] | (ve["participant_articles"] > 0)).map(
        {True: "participant", False: "third_party"}
    )
    return {"entities": ents, "article_entities": ae, "vote_entities": ve}


def records(df: pd.DataFrame, cols: list[str]) -> list[dict]:
    out = []
    for row in df[cols].itertuples(index=False):
        rec = {}
        for c, v in zip(cols, row, strict=True):
            if hasattr(v, "tolist"):
                v = v.tolist()
            if isinstance(v, float) and pd.isna(v):
                v = None
            rec[c] = v
        out.append(rec)
    return out


def normalise(rows: list[dict], ks: list[str], cs: list[str]) -> dict[tuple, tuple]:
    """Rows keyed by their primary key; floats rounded so a round trip compares equal."""
    return {
        tuple(r[k] for k in ks): tuple(
            round(r[c], 9) if isinstance(r[c], float) else r[c] for c in cs
        )
        for r in rows
    }


def phase_store(state: dict) -> None:
    sb = client()
    lk = pd.read_parquet(er.WORK / "mentions_linked.parquet")
    summary = json.loads((er.WORK / "summary.json").read_text())
    wd = er.BilingualWikidata()
    linked_qids = set(lk["qid"].dropna())
    actor_qids = fill_actor_qids(sb, linked_qids, summary, wd)
    actor_qids.to_parquet(er.WORK / "actor_qids.parquet", index=False)
    recs = pd.DataFrame(read_all(sb, "party_recommendations", "vote_id,actor_code,recommendation"))
    t = build_tables(state, actor_qids, recs)
    for name, df in t.items():
        df.to_parquet(er.WORK / f"table_{name}.parquet", index=False)

    ent_cols = ["entity_id", "qid", "label_de", "label_fr", "type", "actor_code", "party_qids",
                "mentions", "articles"]  # fmt: skip
    ae_cols = ["article_id", "entity_id", "mentions", "role"]
    ve_cols = ["vote_id", "entity_id", "articles", "mentions", "participant_articles",
               "participant_share", "recommendation", "party_recommendation",
               "by_recommendation", "label"]  # fmt: skip
    ae = t["article_entities"].rename(columns={"id": "article_id"})
    payload = {
        "entities": records(t["entities"], ent_cols),
        "article_entities": records(ae, ae_cols),
        "vote_entities": records(t["vote_entities"], ve_cols),
    }
    # Replace this run's rows: articles and votes of 2021 only.
    ids = ae["article_id"].unique().tolist()
    for k in range(0, len(ids), 200):
        sb.table("article_entities").delete().in_("article_id", ids[k : k + 200]).execute()
    votes = t["vote_entities"]["vote_id"].unique().tolist()
    sb.table("vote_entities").delete().in_("vote_id", votes).execute()
    for name in ("entities", "article_entities", "vote_entities"):
        rows = payload[name]
        for k in range(0, len(rows), PAGE):
            sb.table(name).upsert(rows[k : k + PAGE]).execute()
        print(f"upserted {len(rows):,} {name}", flush=True)

    # actors.wikidata_qid: found ones only.
    filled = actor_qids.dropna(subset=["qid"])
    for r in actor_qids.itertuples():
        qid = r.qid if isinstance(r.qid, str) else None
        sb.table("actors").update({"wikidata_qid": qid}).eq("actor_code", r.actor_code).execute()

    # Read back and compare with the local rows, column by column.
    keys = {"entities": ["entity_id"], "article_entities": ["article_id", "entity_id"],
            "vote_entities": ["vote_id", "entity_id"]}  # fmt: skip
    cols = {"entities": ent_cols, "article_entities": ae_cols, "vote_entities": ve_cols}
    read_back = {}
    for name in keys:
        remote = read_all(sb, name, ",".join(cols[name]))
        if name != "entities":
            col = "article_id" if name == "article_entities" else "vote_id"
            want_keys = {r[col] for r in payload[name]}
            remote = [r for r in remote if r[col] in want_keys]
        local = normalise(payload[name], keys[name], cols[name])
        back = normalise(remote, keys[name], cols[name])
        read_back[name] = {"local": len(local), "remote": len(back), "identical": local == back,
                           "missing_remote": len(set(local) - set(back)),
                           "extra_remote": len(set(back) - set(local)),
                           "differing": sum(local[k] != back[k] for k in set(local) & set(back))}  # fmt: skip
    remote_actors = {r["actor_code"]: r["wikidata_qid"] for r in read_all(sb, "actors", "actor_code,wikidata_qid")}
    read_back["actors_wikidata_qid"] = {
        "filled": len(filled),
        "identical": all(remote_actors.get(r.actor_code) == (r.qid if isinstance(r.qid, str) else None)
                         for r in actor_qids.itertuples()),
    }
    state["store"] = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "migration": MIGRATION,
        "rows": {k: len(v) for k, v in payload.items()},
        "read_back": read_back,
        "actor_qids": records(actor_qids,
                              ["actor_code", "kind", "qid", "status", "hits"]),  # fmt: skip
    }
    save_state(state)
    print(json.dumps(read_back, indent=1))
    if not all(v["identical"] for v in read_back.values()):
        raise SystemExit("Supabase rows differ from the local tables")


def phase_checks(state: dict) -> None:
    meta = pd.read_parquet(ARTICLES)
    lk = pd.read_parquet(er.WORK / "mentions_linked.parquet")
    t = {n: pd.read_parquet(er.WORK / f"table_{n}.parquet")
         for n in ("entities", "article_entities", "vote_entities")}  # fmt: skip
    actor_qids = pd.read_parquet(er.WORK / "actor_qids.parquet")
    sb = client()
    actors = pd.DataFrame(read_all(sb, "actors", "actor_code,name_de,name_fr,kind"))
    checks: dict = {}

    # Link rate per language and type.
    lk["linked"] = lk["qid"].notna()
    lk["type"] = lk["actor"].str[0].map({"P": "person", "O": "organization"})
    checks["link_rate"] = {
        lang: {"all": float(g["linked"].mean()),
               **{ty: float(h["linked"].mean()) for ty, h in g.groupby("type")},
               "mentions": len(g)}
        for lang, g in lk.groupby("language")
    }  # fmt: skip

    # Cross-lingual nodes for the parties.
    parties = []
    per_q_lang = lk.dropna(subset=["qid"]).groupby(["qid", "language"]).size()
    org = lk[lk["actor"].str[0] == "O"]
    for a in actors[actors["kind"] == "party"].itertuples():
        qid = actor_qids.set_index("actor_code")["qid"].get(a.actor_code)
        qid = qid if isinstance(qid, str) else None
        row = {"actor_code": a.actor_code, "qid": qid,
               "mentions_de": int(per_q_lang.get((qid, "de"), 0)) if qid else 0,
               "mentions_fr": int(per_q_lang.get((qid, "fr"), 0)) if qid else 0}  # fmt: skip
        forms = PARTY_FORMS.get(a.actor_code)
        if forms:
            for lang, fs in zip(("de", "fr"), forms, strict=True):
                g = org[(org["language"] == lang) & org["actor"].str[2:].isin([key(f) for f in fs])]
                row[f"qids_{lang}_by_form"] = g["qid"].fillna("unlinked").value_counts().to_dict()
            top_de = next(iter(row["qids_de_by_form"]), None)
            top_fr = next(iter(row["qids_fr_by_form"]), None)
            row["forms_same_qid"] = bool(top_de and top_de == top_fr and top_de != "unlinked")
        row["status"] = (
            "no QID in actors.wikidata_qid" if not qid else
            "one language only" if (row["mentions_de"] == 0) != (row["mentions_fr"] == 0) else
            "not mentioned" if row["mentions_de"] == row["mentions_fr"] == 0 else
            "same QID in both languages"
        )  # fmt: skip
        if forms and not row["forms_same_qid"] and row["status"] == "same QID in both languages":
            row["status"] = "same QID, but some de/fr forms under another QID"
        parties.append(row)
    checks["parties_cross_lingual"] = parties

    # Region diagnostic, first look.
    langs = lk.groupby("entity")["language"].nunique()
    ve = t["vote_entities"]
    part = set(ve.loc[ve["label"] == "participant", "entity"])
    checks["region_first_look"] = {
        "entities": int(len(langs)),
        "share_one_language_only": float((langs == 1).mean()),
        "participants": len(part),
        "share_one_language_only_participants": float((langs[langs.index.isin(part)] == 1).mean()),
        "linked_entities": int(lk.dropna(subset=["qid"])["qid"].nunique()),
        "share_one_language_only_linked": float(
            (lk.dropna(subset=["qid"]).groupby("qid")["language"].nunique() == 1).mean()),
        "note": "first number only, not the confounder analysis",
    }  # fmt: skip

    # Roles per vote.
    per_vote = {}
    for v, g in ve.groupby("vote_id"):
        rec_orgs = g[g["by_recommendation"]]
        per_vote[v] = {
            "participants": int((g["label"] == "participant").sum()),
            "third_parties": int((g["label"] == "third_party").sum()),
            "participants_by_recommendation": int(g["by_recommendation"].sum()),
            "participants_by_article_role_only": int(((g["label"] == "participant") & ~g["by_recommendation"]).sum()),
            "recommending_orgs_mentioned": len(rec_orgs),
            "recommending_orgs_also_found_by_article_role": int((rec_orgs["participant_articles"] > 0).sum()),
        }  # fmt: skip
    rec_all = ve[ve["by_recommendation"]]
    checks["roles"] = {
        "per_vote": per_vote,
        "recommending_orgs_all_participants": bool((rec_all["label"] == "participant").all()),
        "share_recommending_orgs_found_by_article_role":
            float((rec_all["participant_articles"] > 0).mean()) if len(rec_all) else None,
    }  # fmt: skip

    # Totals.
    ae = t["article_entities"]
    checks["totals"] = {
        "mentions": len(lk),
        "mentions_sum_article_entities": int(ae["mentions"].sum()),
        "mentions_sum_vote_entities": int(ve["mentions"].sum()),
        "mentions_sum_entities": int(t["entities"]["mentions"].sum()),
        "all_equal": len(lk) == ae["mentions"].sum() == ve["mentions"].sum() == t["entities"]["mentions"].sum(),
        "articles_with_entities": int(ae["id"].nunique()),
        "articles": len(meta),
        "every_article_in_article_votes": bool(ae["id"].isin(meta["id"]).all()),
        "article_entities_without_role": int(ae["role"].isna().sum()),
    }  # fmt: skip
    state["checks"] = checks
    save_state(state)
    print(json.dumps(er.nan_to_none(checks), indent=1, ensure_ascii=False)[:6000])
    if not checks["totals"]["all_equal"] or not checks["totals"]["every_article_in_article_votes"]:
        raise SystemExit("totals check failed")


def phase_report(state: dict) -> None:
    lk = pd.read_parquet(er.WORK / "mentions_linked.parquet")
    ents = pd.read_parquet(er.WORK / "table_entities.parquet")
    by_lang = {}
    for lang, g in lk.groupby("language"):
        by_lang[lang] = {"mentions": len(g), "entities": int(g["entity"].nunique()),
                         "linked_entities": int(g["qid"].dropna().nunique()),
                         "share_mentions_linked": float(g["qid"].notna().mean())}  # fmt: skip
    report = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git_commit(),
        "spec": "docs/ner_spec.md",
        "script": "scripts/22_ner.py",
        "config": {
            "year": YEAR, "seed": er.SEED, "slice_per_language": er.SLICE_PER_LANGUAGE,
            "candidates": list(er.CANDIDATES), "reference": er.REFERENCE,
            "openrouter_provider": er.OPENROUTER_PROVIDER, "temperature": 0,
            "reasoning": "disabled", "budget_usd": er.BUDGET_USD,
            "piece_words": er.TAG_PIECE_WORDS, "patch_depth": er.TAG_PATCH_DEPTH,
            "retries": er.TAG_RETRIES,
        },  # fmt: skip
        "prompt_sha": er.PROMPT_SHAS,
        "interpretations": INTERPRETATIONS,
        "input": {k: v for k, v in state["input"].items()},
        "slice": {"seed": state["slice"]["seed"], "by_language": state["slice"]["by_language"],
                  "ids_sha": er.sha(state["slice"]["ids"])},  # fmt: skip
        "gate": state["gate"],
        "full": state.get("full"),
        "link": state.get("link"),
        "roles": state.get("roles"),
        "store": state.get("store"),
        "checks": state.get("checks"),
        "counts": {
            "by_language": by_lang,
            "entities": len(ents),
            "entities_linked": int(ents["qid"].notna().sum()),
            "mentions": len(lk),
        },
        "cost_usd": {"total": er.spent_so_far(),
                     "by_model": {p.stem.removeprefix("calls_"): sum(json.loads(x)["cost"] for x in p.read_text().splitlines())
                                  for p in sorted(er.WORK.glob("calls_*.jsonl"))}},  # fmt: skip
        "runtime": state.get("runtime"),
        "limits": LIMITS,
    }
    OUT.write_text(json.dumps(er.nan_to_none(report), indent=2, ensure_ascii=False) + "\n")
    print(f"wrote {OUT.relative_to(REPO_ROOT)}")


PHASES = {
    "slice": phase_slice,
    "gate": phase_gate,
    "full": phase_full,
    "link": phase_link,
    "roles": phase_roles,
    "store": phase_store,
    "checks": phase_checks,
    "report": phase_report,
}


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in PHASES:
        print(f"usage: 22_ner.py {{{'|'.join(PHASES)}}}")
        return 2
    er.WORK.mkdir(parents=True, exist_ok=True)
    er.LOGS.mkdir(parents=True, exist_ok=True)
    name = sys.argv[1]
    state = load_state()
    t0 = time.monotonic()
    fn = PHASES[name]
    try:
        if asyncio.iscoroutinefunction(fn):
            asyncio.run(fn(state))
        else:
            fn(state)
    except (er.BudgetExceededError, ExceptionGroup) as e:
        budget = e if isinstance(e, er.BudgetExceededError) else next(
            (x for x in e.exceptions if isinstance(x, er.BudgetExceededError)), None
        )
        if budget is None:
            raise
        print(f"BUDGET STOP: {budget}", flush=True)
        return 3
    state = load_state()
    state.setdefault("runtime", {})[name] = state.get("runtime", {}).get(name, 0) + round(time.monotonic() - t0)
    save_state(state)
    print(f"phase {name} done in {time.monotonic() - t0:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
