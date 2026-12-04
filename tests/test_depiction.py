"""The pure rules of the depiction run (docs/depiction_spec.md § 3, § 7)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediapos.depiction import (
    ALL_ITEMS,
    INDEX_ITEMS,
    PROMPT_SHA,
    RESPONSE_SCHEMA,
    USER_TEMPLATE,
    Pair,
    aggregate_index,
    aggregate_overall,
    article_of_prompt,
    build_user_prompt,
    call_index,
    call_key,
    codebook_text,
    item_value,
    largest_remainder,
    leak_count,
    leak_terms,
    majority,
    mask_text,
    sha256,
    validate,
)

FIXTURES = Path(__file__).parent / "fixtures" / "depiction_cases.json"

# ---------------------------------------------------------------- masking ----


def test_mask_last_to_first_and_overlaps_merged():
    text = "Christoph Blocher sagt, Blocher lacht."
    out = mask_text(text, [(24, 31), (0, 17), (10, 17)], "Person A")
    assert out == "Person A sagt, Person A lacht."


def test_mask_keeps_french_elision():
    text = "Selon l'UDC et d’UDC, l'UDC."
    out = mask_text(text, [(6, 11), (15, 20), (22, 27)], "Organisation A")
    assert out == "Selon l'Organisation A et d’Organisation A, l'Organisation A."
    # A span without the elided article is masked as is.
    assert mask_text("l'UDC", [(2, 5)], "Organisation A") == "l'Organisation A"


def test_masked_prompt_uses_language_mask_and_no_spellings_line():
    text = "Blocher kommt. Blocher geht."
    pair = Pair("1", "Q1", "Q1", "person", "fr", ((0, 7), (15, 22)), ("Blocher",))
    prompt, leaks = build_user_prompt(text, pair, "masked", "Titre")
    assert "Target: Personne A\n" in prompt
    assert "Also referred to as" not in prompt
    assert "Blocher" not in prompt
    assert leaks == 0
    assert article_of_prompt(prompt) == "Personne A kommt. Personne A geht."
    de = Pair("1", "Q1", "Q1", "person", "de", ((0, 7),), ("Blocher",))
    assert "Target: Person A\n" in build_user_prompt(text, de, "masked", "T")[0]


def test_unmasked_prompt_uses_most_frequent_spelling():
    pair = Pair(
        "1", "Q1", "Q1", "organization", "de", ((0, 3),), ("SVP", "Volkspartei")
    )
    prompt, leaks = build_user_prompt("SVP x", pair, "unmasked", "Titel")
    assert prompt.startswith("Proposal: Titel\nTarget: SVP\nType: organization\n")
    assert "Also referred to as: Volkspartei" in prompt
    assert leaks is None


# ---------------------------------------------------------------- leaks ----


def test_leak_terms_surname_party_labels_and_abbreviations():
    terms, abbr = leak_terms(["Blocher", "CB"], "person", ["Christoph Blocher"], False)
    assert terms == ["Blocher"]  # "CB" is under three characters
    terms, _ = leak_terms(["Ch. Blocher"], "person", ["Christoph Blocher"], False)
    assert terms == ["Ch. Blocher", "Blocher"]
    terms, abbr = leak_terms(
        ["SVP", "SP"],
        "organization",
        ["Schweizerische Volkspartei", "Union démocratique du centre"],
        True,
    )
    assert (
        "Schweizerische Volkspartei" in terms
        and "Union démocratique du centre" in terms
    )
    assert "SVP" in terms and "SP" not in terms  # under three characters
    assert abbr == ["SVP", "SP"]
    # Labels of a non-party organisation are not leak terms.
    terms, _ = leak_terms(["Economiesuisse"], "organization", ["Économiesuisse"], False)
    assert terms == ["Economiesuisse"]


def test_leak_count_word_boundaries_and_compounds():
    terms, abbr = ["Blocher"], []
    assert leak_count("Blocher und Blochers Partei, Blocherianer", terms, abbr) == 1
    # Two-capital abbreviation counts only as the first part of a compound.
    assert leak_count("SP-Nationalrat und SP sagt", [], ["SP"]) == 1
    # Longest term first: one leak, not two.
    assert leak_count("Christoph Blocher", ["Christoph Blocher", "Blocher"]) == 1


# ------------------------------------------------------------- validation ----


def answer(**over) -> dict:
    base = {
        "prominence": "central",
        "voice": "quoted",
        "journalist": {"value": "none", "quote": ""},
        "others": {"value": "none", "rebuttal": False, "quote": ""},
        "outcome": {"value": "none", "quote": ""},
        "competence": {"value": "none", "quote": ""},
        "integrity": {"value": "none", "quote": ""},
        "headline_frame": {"value": "none", "quote": ""},
        "position": {"value": "unstated", "quote": ""},
        "overall": "0",
    }
    base.update(over)
    return base


TEXT = "Person A  poltert­laut. Die Gegner kritisieren Person A scharf."


def test_valid_call_and_quote_with_whitespace_and_soft_hyphen():
    a = answer(journalist={"value": "-1", "quote": "Person A poltertlaut."})
    p = validate(json.dumps(a), TEXT)
    assert p.valid and p.values["journalist"] == "-1" and not p.voided


def test_quote_not_found_voids_only_its_item():
    a = answer(
        journalist={"value": "-1", "quote": "erfunden"},
        others={
            "value": "criticism",
            "rebuttal": False,
            "quote": "kritisieren Person A",
        },
    )
    p = validate(json.dumps(a), TEXT)
    assert p.valid
    assert p.values["journalist"] is None and p.voided == {"journalist": "not_found"}
    assert p.values["others"] == "criticism"


def test_missing_quote_voids_item_but_zero_and_none_need_none():
    a = answer(
        competence={"value": "1", "quote": ""}, integrity={"value": "0", "quote": ""}
    )
    p = validate(json.dumps(a), TEXT)
    assert p.valid and p.voided == {"competence": "missing"}
    assert p.values["integrity"] == "0"


@pytest.mark.parametrize(
    "bad",
    [
        "not json",
        json.dumps(answer(prominence="lead")),
        json.dumps(answer(journalist={"value": "2", "quote": "x"})),
        json.dumps(answer(others={"value": "none", "quote": ""})),  # no rebuttal
        json.dumps(answer(overall="n/a")),  # n/a without passing
        json.dumps(answer(prominence="passing")),  # passing without n/a
        json.dumps({k: v for k, v in answer().items() if k != "voice"}),
    ],
)
def test_invalid_calls(bad):
    p = validate(bad, TEXT)
    assert not p.valid and p.error
    assert all(v is None for v in p.values.values())


def test_overall_integer_accepted_and_fence_tolerated():
    a = answer(overall=-1)
    p = validate("```json\n" + json.dumps(a) + "\n```", TEXT)
    assert p.valid and p.values["overall"] == "-1"


def test_schema_requires_every_item():
    assert set(RESPONSE_SCHEMA["required"]) == set(ALL_ITEMS)
    assert RESPONSE_SCHEMA["properties"]["others"]["required"] == [
        "value",
        "rebuttal",
        "quote",
    ]


# ---------------------------------------------------------------- mapping ----


def test_item_mapping():
    assert item_value("journalist", "-1") == -1.0
    assert item_value("journalist", "none") is None
    assert item_value("others", "criticism", rebuttal=False) == -1.0
    assert item_value("others", "criticism", rebuttal=True) == -0.5
    assert item_value("others", "praise", rebuttal=True) == 1.0
    assert item_value("others", "both") == 0.0
    assert item_value("outcome", "failure") == -1.0
    assert item_value("outcome", "mixed") == 0.0
    assert item_value("outcome", None) is None


def test_index_is_unweighted_mean_of_present_items():
    v = {
        "prominence": "central",
        "journalist": "-1",
        "others": "criticism",
        "outcome": "success",
        "competence": "none",
        "integrity": None,  # voided
        "headline_frame": "0",
    }
    assert call_index(v, rebuttal=True) == pytest.approx((-1 - 0.5 + 1 + 0) / 4)
    assert call_index(v, rebuttal=True, items=("journalist", "outcome")) == 0.0


def test_index_null_when_passing_or_nothing_present():
    v = {n: "none" for n in INDEX_ITEMS} | {"prominence": "secondary"}
    assert call_index(v, False) is None
    v = {n: "-1" for n in INDEX_ITEMS} | {"prominence": "passing"}
    assert call_index(v, False) is None


# ------------------------------------------------------------ aggregation ----


def test_pair_index_median_needs_two():
    assert aggregate_index([0.5, None, -0.5])["index"] == 0.0
    assert aggregate_index([1.0, None, None])["index"] is None
    out = aggregate_index([1.0, 0.0, 0.5])
    assert out["index"] == 0.5 and out["index_mean"] == 0.5 and out["n_index"] == 3


def test_majority_and_split():
    assert majority(["quoted", "quoted", "none"]) == "quoted"
    assert majority(["quoted", "interview", "none"]) == "split"
    assert majority(["quoted", None, None]) is None
    assert majority(["-1", "-1", None]) == "-1"


def test_overall_as_v1():
    assert aggregate_overall(["-1", "1", "n/a"])["overall"] == 0.0
    out = aggregate_overall(["n/a", "n/a", "1"])
    assert out["overall_is_na"] and out["overall"] is None


def test_largest_remainder_allocates_exactly():
    alloc = largest_remainder({"a": 10, "b": 5, "c": 1}, 6)
    assert sum(alloc.values()) == 6 and alloc["a"] == 4 and alloc["b"] == 2
    assert largest_remainder({"a": 2, "b": 2}, 4) == {"a": 2, "b": 2}


# ---------------------------------------------------------------- keys ----


def test_key_is_deterministic_and_field_sensitive():
    k = call_key("1", "Q1", "mistral", "masked", 0, "c", "p")
    assert k == call_key("1", "Q1", "mistral", "masked", 0, "c", "p")
    assert k != call_key("1", "Q1", "mistral", "masked", 1, "c", "p")
    assert k != call_key("1", "Q1", "gemini", "masked", 0, "c", "p")
    assert len(k) == 64


def test_codebook_frozen_at_2_0():
    # Frozen at the pilot gate (2026-12-04): any edit of the prompt text fails here.
    assert sha256(codebook_text()).startswith("12c6e620da78973026ad")


def test_prompt_sha_and_codebook_start():
    assert PROMPT_SHA == sha256(USER_TEMPLATE)
    assert codebook_text().startswith("## The task")


# ---------------------------------------------------------------- fixtures ----


def test_fixtures_are_masked_and_expected_values_in_lists():
    cases = json.loads(FIXTURES.read_text())["cases"]
    assert len(cases) == 8
    for c in cases:
        mask = {"person": {"de": "Person A", "fr": "Personne A"}}.get(
            c["kind"], {}
        ).get(c["language"], "Organisation A")
        assert mask in c["text"]
        for item in c["expected"]:
            assert item in ALL_ITEMS or item == "rebuttal"
