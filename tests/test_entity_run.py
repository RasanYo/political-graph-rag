import pandas as pd

from mediapos import actors
from mediapos.entity_run import (
    actors_bilingual,
    cohen_kappa,
    current_parties,
    french_lexicon,
    set_f1,
    wellformed,
)


def test_french_lexicon_is_restored_and_german_unchanged():
    before = (actors.TITLES, actors.ARTICLES, actors.BALLOT, actors.STOP_WORDS)
    with french_lexicon():
        assert actors.strip_title("conseillère fédérale anne exemple") == "anne exemple"
    assert (actors.TITLES, actors.ARTICLES, actors.BALLOT, actors.STOP_WORDS) == before
    assert actors.strip_title("der bundesrat hans exempel") == "hans exempel"
    assert actors.strip_title("conseillère fédérale anne exemple") == (
        "conseillère fédérale anne exemple"
    )


def test_actors_bilingual_strips_elision_in_french_only():
    m = pd.DataFrame(
        {
            "id": ["a", "a", "b"],
            "language": ["fr", "fr", "de"],
            "mention": ["l'UDC", "UDC", "SVP"],
            "entity": ["O1", "O1", "O1"],
            "filled": [False, False, False],
        }
    )
    out = actors_bilingual(m)
    assert set(out["actor"]) == {"O:udc", "O:svp"}
    assert "l'UDC" in set(out["surface"])


def test_wellformed_rejects_nested_and_stray_tags():
    assert wellformed('Die <e id="O1">SVP</e> und <e id="P1">Muster</e>.')
    assert not wellformed('Die <e id="O1">SVP <e id="P1">X</e></e>.')
    assert not wellformed('Die <e id="O1">SVP und.')


def test_kappa_and_f1():
    assert cohen_kappa(["p", "t", "p", "t"], ["p", "t", "p", "t"]) == 1.0
    assert abs(cohen_kappa(["p", "p", "t", "t"], ["p", "t", "p", "t"])) < 1e-12
    f = set_f1({"a": {"x", "y"}}, {"a": {"x", "z"}}, ["a"])
    assert (f["tp"], f["fp"], f["fn"]) == (1, 1, 1)
    assert f["f1"] == 0.5


def test_current_parties_prefers_claims_without_end_date():
    def claim(q, ended=False):
        c = {"mainsnak": {"datavalue": {"value": {"id": q}}}}
        if ended:
            c["qualifiers"] = {"P582": []}
        return c

    entity = {"claims": {"P102": [claim("Q1", ended=True), claim("Q2")]}}
    assert current_parties(entity) == ["Q2"]
    assert current_parties({"claims": {"P102": [claim("Q1", ended=True)]}}) == ["Q1"]
