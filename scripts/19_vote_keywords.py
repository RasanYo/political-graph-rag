"""Build and freeze the stage-1 keyword lists of the vote filter.

    .venv/bin/python -u scripts/19_vote_keywords.py

Spec: docs/vote_filter_spec.md, "Stage 1", step 1. For every federal proposal
voted on in 2018-2026, a keyword list in German and in French:

- `official`: the official title (Swissvotes `titel_off_*`);
- `official_inner`: the part of the official title inside guillemets, and the
  part inside its last parentheses (often the popular name);
- `short`: the short title (Swissvotes `titel_kurz_*`), and its inner part;
- `llm`: common variants proposed ONCE by Claude Opus 5.5 from the titles only,
  one call per voting day. Only Swissvotes titles are sent; no article text.

Writes data/out/vote_keywords.csv and data/out/vote_keywords.json (hash, model,
prompt, cost). The CSV is frozen: if it exists, the script refuses to run, so
the lists cannot be edited after a stage-2 result has been seen.
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import UTC, datetime

import anthropic
import pandas as pd
from dotenv import load_dotenv

from mediapos import vote_filter as vf
from mediapos.config import DATA_OUT, DATA_RAW
from mediapos.manifest import sha256_file

OUT_CSV = DATA_OUT / "vote_keywords.csv"
OUT_JSON = DATA_OUT / "vote_keywords.json"
SWISSVOTES = DATA_RAW / "swissvotes" / "swissvotes_dataset.csv"
MODEL = vf.OPUS
FROM, TO = "2018-01-01", "2026-12-31"

SYSTEM = """You help build a keyword pre-filter that finds Swiss newspaper articles \
about federal popular votes.

For each proposal you get its official and short titles in German and French. List the \
expressions that Swiss German-language and French-language media commonly use to NAME \
that specific proposal: its popular name or nickname, the initiative's name with and \
without "Initiative"/"initiative", the law's common name, known abbreviations, and \
spelling variants (hyphenated or not).

Rules:
- Each expression must point to THIS proposal, not to its general topic. Do not list \
single generic words (for example "AHV", "Armee", "Klima", "EU", "Covid", "Steuern", \
"immigration", "retraites").
- Use the forms journalists write, not descriptions.
- 3 to 12 expressions per language and per proposal; no duplicates of the titles given.
- Do not invent facts; when unsure of a nickname, leave it out."""

SCHEMA = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "proposals": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "de": {"type": "array", "items": {"type": "string"}},
                        "fr": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["id", "de", "fr"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["proposals"],
        "additionalProperties": False,
    },
}


def inner_parts(title: str) -> list[str]:
    """Text inside «...», and inside the last (...) of a title."""
    out = re.findall(r"«([^»]+)»", title or "")
    paren = re.findall(r"\(([^()]+)\)", title or "")
    if paren:
        out.append(paren[-1])
    return [s.strip() for s in out if len(s.strip()) >= 4]


def day_message(day: vf.VotingDay) -> str:
    lines = [f"Voting day {day.day.isoformat()}. Proposals:"]
    for p in day.proposals:
        lines += [
            f'- id "{p.anr}"',
            f"  de official: {p.title_official['de']}",
            f"  de short: {p.title_short['de']}",
            f"  fr official: {p.title_official['fr']}",
            f"  fr short: {p.title_short['fr']}",
        ]
    return "\n".join(lines)


def main() -> int:
    if OUT_CSV.exists():
        print(f"{OUT_CSV.relative_to(DATA_OUT.parent.parent)} exists and is frozen.")
        return 1
    load_dotenv()
    days = vf.voting_days(SWISSVOTES, FROM, TO)
    client = anthropic.Anthropic(max_retries=6)
    rows: list[dict] = []
    usage_total = {"input_tokens": 0, "output_tokens": 0}
    usd = 0.0
    for day in days:
        r = client.messages.create(
            model=MODEL,
            max_tokens=16_000,
            output_config={"effort": "medium", "format": SCHEMA},
            system=SYSTEM,
            messages=[{"role": "user", "content": day_message(day)}],
        )
        if r.stop_reason != "end_turn":
            raise SystemExit(f"{day.day}: stop_reason {r.stop_reason}")
        usage_total["input_tokens"] += r.usage.input_tokens
        usage_total["output_tokens"] += r.usage.output_tokens
        usd += (
            r.usage.input_tokens * vf.PRICES[MODEL]["in"]
            + r.usage.output_tokens * vf.PRICES[MODEL]["out"]
        ) / 1e6
        text = next(b.text for b in r.content if b.type == "text")
        llm = {p["id"]: p for p in json.loads(text)["proposals"]}
        missing = set(day.ids) - set(llm)
        if missing:
            raise SystemExit(f"{day.day}: no variants for {sorted(missing)}")
        for p in day.proposals:
            for lang in ("de", "fr"):
                cand = [(p.title_official[lang], "official")]
                cand += [
                    (s, "official_inner") for s in inner_parts(p.title_official[lang])
                ]
                cand += [(p.title_short[lang], "short")]
                cand += [(s, "short_inner") for s in inner_parts(p.title_short[lang])]
                cand += [(s, "llm") for s in llm[p.anr][lang]]
                seen: set[str] = set()
                for kw, source in cand:
                    key = vf.normalise(kw).strip()
                    if len(key) < 3 or key in seen:
                        continue
                    seen.add(key)
                    rows.append(
                        {
                            "voting_day": day.day.isoformat(),
                            "anr": p.anr,
                            "language": lang,
                            "keyword": kw.strip(),
                            "source": source,
                        }
                    )
        print(
            f"{day.day}: {len(day.proposals)} proposals, ${usd:.3f} so far", flush=True
        )

    df = pd.DataFrame(rows)
    df.to_csv(OUT_CSV, index=False)
    report = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "spec": "docs/vote_filter_spec.md",
        "model": MODEL,
        "effort": "medium",
        "system_prompt_sha256": hashlib.sha256(SYSTEM.encode()).hexdigest(),
        "input": "Swissvotes titles only (titel_off_*, titel_kurz_*); no article text",
        "voting_days": len(days),
        "proposals": int(df["anr"].nunique()),
        "keywords": len(df),
        "by_source": df["source"].value_counts().to_dict(),
        "usage": usage_total,
        "usd": round(usd, 4),
        "csv_sha256": sha256_file(OUT_CSV),
        "frozen": "the CSV is never edited after this run; the script refuses to "
        "overwrite it",
    }
    OUT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(
        json.dumps(
            {k: report[k] for k in ("proposals", "keywords", "by_source", "usd")}
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
