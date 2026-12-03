"""The pure rules of the LLM tone run (docs/tone_llm_spec.md § 3, § 7)."""

from __future__ import annotations

import json

import pandas as pd
import pytest

from mediapos.tone_llm import (
    NA,
    PROMPT_SHA,
    Pair,
    aggregate,
    article_of_prompt,
    build_pairs,
    build_user_prompt,
    call_key,
    codebook_text,
    leak_count,
    leak_terms,
    mask_text,
    merge_spans,
    pair_table,
    quote_found,
    spellings_by_frequency,
    validate,
)

# ---------------------------------------------------------------- masking ----


def test_mask_last_to_first_keeps_offsets():
    text = "Blocher sagt, Blocher lacht."
    out = mask_text(text, [(0, 7), (14, 21)], "Person A")
    assert out == "Person A sagt, Person A lacht."


def test_mask_order_of_spans_does_not_matter():
    text = "SVP und SVP-Fraktion"
    assert mask_text(text, [(8, 11), (0, 3)], "Organisation A") == mask_text(
        text, [(0, 3), (8, 11)], "Organisation A"
    )


def test_overlapping_spans_are_merged_first():
    assert merge_spans([(5, 10), (0, 3), (8, 12), (12, 14)]) == [(0, 3), (5, 14)]
    text = "Christoph Blocher redet."
    # "Christoph Blocher" and "Blocher" overlap: one mask, not two.
    out = mask_text(text, [(0, 17), (10, 17)], "Person A")
    assert out == "Person A redet."


def test_mask_shorter_and_longer_replacements():
    text = "A B C"
    assert mask_text(text, [(0, 1), (4, 5)], "Person A") == "Person A B Person A"
    assert mask_text("Schweizerische Volkspartei!", [(0, 26)], "Organisation A") == (
        "Organisation A!"
    )


# ------------------------------------------------------------- leak count ----


def test_leak_terms_surname_for_persons_only():
    assert "Blocher" in leak_terms(["Christoph Blocher"], "person", "Christoph Blocher")
    assert leak_terms(["EU"], "organization", "Europäische Union") == []
    assert leak_terms(["SVP"], "organization", "Schweizerische Volkspartei") == ["SVP"]


def test_leak_count_word_boundaries():
    terms = leak_terms(["SVP"], "organization", "Schweizerische Volkspartei")
    # "SVP-Doyen" is a leak; "SVPler" is one word, not the name on its own.
    assert leak_count("Der SVP-Doyen und die SVPler.", terms) == 1


def test_leak_count_longest_first_no_double_count():
    terms = leak_terms(["Christoph Blocher", "Blocher"], "person", "Christoph Blocher")
    assert leak_count("Christoph Blocher, später Blocher.", terms) == 2


def test_leak_count_zero_when_fully_masked():
    text = "Blocher sagt, Blocher lacht."
    masked = mask_text(text, [(0, 7), (14, 21)], "Person A")
    assert (
        leak_count(masked, leak_terms(["Blocher"], "person", "Christoph Blocher")) == 0
    )


# ---------------------------------------------------------------- prompts ----


def make_pair(**kw) -> Pair:
    base = dict(
        article_id="1",
        entity="Q1",
        kind="person",
        label="Christoph Blocher",
        spans=((0, 7), (14, 21)),
        spellings=("Blocher",),
    )
    return Pair(**(base | kw))


def test_spellings_most_frequent_first_ties_by_position():
    got = spellings_by_frequency([(30, "B"), (0, "A"), (10, "B"), (20, "C")])
    assert got == ["B", "A", "C"]


def test_unmasked_prompt_lists_other_spellings():
    p = make_pair(spellings=("Blocher", "Christoph Blocher"))
    prompt, leaks = build_user_prompt("Blocher sagt, Blocher lacht.", p, "unmasked")
    assert leaks is None
    assert prompt.startswith("Target: Blocher\nType: person\n")
    assert "Also referred to as: Christoph Blocher\n" in prompt


def test_unmasked_prompt_without_other_spellings_has_no_line():
    prompt, _ = build_user_prompt(
        "Blocher sagt, Blocher lacht.", make_pair(), "unmasked"
    )
    assert "Also referred to as" not in prompt


def test_masked_prompt_hides_the_target():
    prompt, leaks = build_user_prompt(
        "Blocher sagt, Blocher lacht.", make_pair(), "masked"
    )
    assert prompt.startswith("Target: Person A\n")
    assert "Blocher" not in prompt
    assert article_of_prompt(prompt) == "Person A sagt, Person A lacht."
    assert leaks == 0


def test_build_pairs_from_mentions():
    mentions = pd.DataFrame(
        {
            "id": ["1", "1", "1", "2"],
            "start": [0, 14, 30, 0],
            "end": [7, 21, 33, 3],
            "mention": ["Blocher", "Blocher", "SVP", "SVP"],
            "entity": ["Q1", "Q1", "Q2", "Q2"],
        }
    )
    entities = pd.DataFrame(
        {
            "entity": ["Q1", "Q2"],
            "label": ["Christoph Blocher", "SVP"],
            "kind": ["mixed", "organization"],
        }
    )
    pairs = build_pairs(mentions, entities)
    assert [(p.article_id, p.entity) for p in pairs] == [
        ("1", "Q1"),
        ("1", "Q2"),
        ("2", "Q2"),
    ]
    assert pairs[0].kind == "person"  # mixed is scored as a person
    assert pairs[0].spans == ((0, 7), (14, 21))


def test_codebook_starts_at_the_question():
    system = codebook_text()
    assert system.startswith("## The question")
    assert "Worked cases" in system
    assert "**Version:**" not in system  # the version line stays out of the prompt


# ------------------------------------------------------------------- keys ----


def test_key_is_deterministic_and_covers_every_field():
    args = ("a1", "Q1", "m", "masked", 0, "cb", PROMPT_SHA)
    k = call_key(*args)
    assert k == call_key(*args)
    assert len(k) == 64
    for i in range(len(args)):
        changed = list(args)
        changed[i] = 1 if i == 4 else f"{args[i]}x"
        assert call_key(*changed) != k, i


# ---------------------------------------------------------- quote checking ----


def test_quote_found_after_collapsing_whitespace():
    text = "Er sagte:\n  «Das ist\tfalsch.»"
    assert quote_found("«Das ist falsch.»", text)
    assert quote_found("Er sagte: «Das", text)
    assert not quote_found("«Das ist richtig.»", text)
    assert not quote_found("   ", text)


def test_quote_found_ignores_soft_hyphens_only():
    text = "mit EU-\u00adParlamentariern, etwa"
    assert quote_found("mit EU-Parlamentariern, etwa", text)
    assert not quote_found("mit EU-Parlamentariern. etwa", text)
    assert not quote_found('"mit EU-Parlamentariern"', text)  # verbatim: no wrapping


def resp(label, quotes, cues):
    return json.dumps({"label": label, "quotes": quotes, "cues": cues})


TEXT = "Person A gewinnt die Abstimmung. Die Gegner sind enttäuscht."


def test_validate_valid_label():
    p = validate(resp(1, ["Person A gewinnt die Abstimmung."], ["outcome"]), TEXT)
    assert p.valid and p.label == 1 and p.is_na is False
    assert (p.n_quotes, p.n_quotes_valid) == (1, 1)


def test_validate_na_needs_no_quote():
    p = validate(resp(NA, [], ["passing_mention"]), TEXT)
    assert p.valid and p.label is None and p.is_na is True


def test_validate_no_valid_quote_is_invalid():
    p = validate(resp(-1, ["Person A verliert."], ["outcome"]), TEXT)
    assert not p.valid and p.error == "no valid quote" and p.label is None
    assert (p.n_quotes, p.n_quotes_valid) == (1, 0)


def test_validate_rejects_unknown_cue_and_label():
    assert validate(resp(1, [TEXT], ["vibes"]), TEXT).error.startswith("cues")
    assert validate(resp(3, [TEXT], ["outcome"]), TEXT).error.startswith("label")
    assert validate(resp("1", [TEXT], ["outcome"]), TEXT).error.startswith("label")
    assert validate(resp(True, [TEXT], ["outcome"]), TEXT).error.startswith("label")


def test_validate_unparsable_and_fenced():
    assert validate("not json", TEXT).error.startswith("unparsable")
    assert validate(None, TEXT).error.startswith("unparsable")
    fenced = "```json\n" + resp(0, [TEXT], ["outcome"]) + "\n```"
    assert validate(fenced, TEXT).valid


# ------------------------------------------------------------ aggregation ----


def test_aggregate_median_of_three():
    a = aggregate([-2, 1, 2])
    assert a == {
        "n_valid": 3,
        "is_na": False,
        "median": 1.0,
        "mean": pytest.approx(1 / 3),
    }


def test_aggregate_na_majority():
    a = aggregate([NA, NA, 1])
    assert a["is_na"] is True and a["n_valid"] == 1 and a["median"] is None


def test_aggregate_fewer_than_two_valid_is_null():
    assert aggregate([1, None, NA])["median"] is None
    assert aggregate([1, None, NA])["mean"] is None
    assert aggregate([1, -1, None]) == {
        "n_valid": 2,
        "is_na": False,
        "median": 0.0,
        "mean": 0.0,
    }


def test_pair_table_matches_rules():
    rows = []
    for cond, labels in (("unmasked", [2, 1, None]), ("masked", [0, NA, NA])):
        for model, lab in zip(("haiku", "mistral", "qwen"), labels, strict=True):
            rows.append(
                {
                    "article_id": "1",
                    "entity": "Q1",
                    "replicate": 0,
                    "codebook_sha": "c",
                    "prompt_sha": "p",
                    "condition": cond,
                    "model": model,
                    "label": lab if isinstance(lab, int) else None,
                    "is_na": lab == NA,
                    "error": "no valid quote" if lab is None else None,
                    "leak_count": 2 if cond == "masked" else None,
                }
            )
    t = pair_table(pd.DataFrame(rows), ["haiku", "mistral", "qwen"])
    r = t.iloc[0]
    assert (r.u_haiku, r.u_mistral) == (2, 1) and pd.isna(r.u_qwen)
    assert r.u_median == 1.5 and r.u_n_valid == 2 and not r.u_is_na
    assert r.m_is_na and r.m_n_valid == 1 and pd.isna(r.m_median)
    assert pd.isna(r.delta_median)
    assert r.m_leak_count == 2
