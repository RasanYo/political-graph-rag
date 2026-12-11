import itertools
import json

import numpy as np
import pytest

from mediapos import vote_stance as vs
from mediapos.config import REPO_ROOT

FIXTURES = REPO_ROOT / "tests" / "fixtures" / "vote_stance_cases.json"


# -------------------------------------------------------------- codebook ----


def test_codebook_parts_and_templates():
    cb = vs.load_codebook()
    assert cb["axes_system"].startswith("You code Swiss federal popular votes")
    assert cb["axes_system"].rstrip().endswith('"economy": {...}}')
    assert cb["stance_system"].startswith("You read one news article")
    assert "<!--" not in cb["axes_system"] + cb["stance_system"]
    assert "{vote_id}" in cb["axes_template"] and "{title_en}" in cb["axes_template"]
    assert "{body}" in cb["stance_template"] and "{lag_phrase}" in cb["stance_template"]
    # The version line is outside both parts: the shas do not depend on it.
    assert "Version" not in cb["axes_system"] + cb["stance_system"]


def test_prompts_fill_every_field():
    vote = {
        "vote_id": "999",
        "date": "2030-01-01",
        "type": "popular initiative",
        "title_de": "D",
        "title_fr": "F",
        "title_en": "E",
    }
    p = vs.axes_prompt(vote)
    assert "Vote number: 999" in p and "Type: popular initiative" in p and "{" not in p
    art = {
        "voting_day": "2030-01-01",
        "local_date": "2029-12-30",
        "lag_days": -2,
        "head": "H",
        "subhead": "",
        "body": "B",
    }
    p = vs.stance_prompt(art, "Title")
    assert p.startswith("Proposal: Title\n")
    assert "(2 days before the voting day)" in p
    assert "Subheadline: \n" in p and p.endswith("Article:\nB\n")


def test_lag_phrase():
    assert vs.lag_phrase(0) == "on the voting day"
    assert vs.lag_phrase(-1) == "1 day before the voting day"
    assert vs.lag_phrase(3) == "3 days after the voting day"


# ------------------------------------------------------------ validation ----


def axes_json(**over) -> str:
    obj = {a: {"value": "n/a", "reason": "r"} for a in vs.THEMATIC}
    obj["left_right"] = {"value": 1, "reason": "r"}
    obj.update(over)
    return json.dumps(obj)


def test_validate_axes_accepts_strings_and_na():
    p = vs.validate_axes(axes_json(environment={"value": "-1", "reason": "x"}))
    assert p.valid and p.values["left_right"] == "1" and p.values["environment"] == "-1"
    assert p.values["welfare"] == vs.NA and p.reasons["environment"] == "x"


@pytest.mark.parametrize(
    "over",
    [
        {"left_right": {"value": "n/a", "reason": "r"}},  # never n/a
        {"welfare": {"value": 2, "reason": "r"}},
        {"economy": {"value": True, "reason": "r"}},
        {"migration": {"value": 0.5, "reason": "r"}},
    ],
)
def test_validate_axes_rejects_out_of_list(over):
    p = vs.validate_axes(axes_json(**over))
    assert not p.valid and all(v is None for v in p.values.values())


def test_validate_axes_missing_key_and_truncated():
    obj = json.loads(axes_json())
    del obj["economy"]
    assert not vs.validate_axes(json.dumps(obj)).valid
    assert not vs.validate_axes(axes_json(), finished=False).valid
    assert not vs.validate_axes("no json here").valid


def test_first_json_object_in_prose_and_fence():
    assert vs.first_json_object('Sure: {"label": "pro"} done') == {"label": "pro"}
    assert vs.first_json_object('```json\n{"a": {"b": 1}}\n```') == {"a": {"b": 1}}
    with pytest.raises(ValueError):
        vs.first_json_object("[1, 2]")


def test_validate_stance_evidence_check():
    text = "Der Bund zahlt die Hälfte.\nDie Ge­meinden   tragen den Rest."
    ok = vs.validate_stance(
        json.dumps({"label": "pro", "evidence": "Die Gemeinden tragen", "reason": "r"}),
        text,
    )
    assert ok.valid and ok.quote_ok is True
    bad = vs.validate_stance(
        json.dumps({"label": "con", "evidence": "nicht im Text", "reason": "r"}), text
    )
    assert bad.valid and bad.label == "con" and bad.quote_ok is False  # label kept
    empty = vs.validate_stance(
        json.dumps({"label": "mixed", "evidence": "", "reason": ""}), text
    )
    assert empty.valid and empty.quote_ok is False
    noarg = vs.validate_stance(
        json.dumps({"label": "no_argument", "evidence": "", "reason": ""}), text
    )
    assert noarg.valid and noarg.quote_ok is None
    inv = vs.validate_stance(json.dumps({"label": "positive"}), text)
    assert not inv.valid and inv.label is None and inv.quote_ok is None


# ------------------------------------------------------------- majorities ----


@pytest.mark.parametrize(
    ("labels", "expected"),
    [
        (["pro", "pro", "pro"], ("pro", "unanimous")),
        (["pro", "pro", "con"], ("pro", "majority")),
        (["pro", "con", "pro"], ("pro", "majority")),
        (["pro", "con", "mixed"], (None, "split")),
        (["pro", "pro", None], ("pro", "majority")),
        (["pro", "con", None], (None, "split")),
        (["pro", None, None], (None, "incomplete")),
        ([None, None, None], (None, "incomplete")),
        (["no_argument", "no_argument", "neutral"], ("no_argument", "majority")),
    ],
)
def test_majority_label_all_tie_cases(labels, expected):
    assert vs.majority_label(labels) == expected


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        (["1", "1", "1"], ("1", "unanimous")),
        (["1", "0", "1"], ("1", "majority")),
        (["n/a", "n/a", "1"], ("n/a", "majority")),
        (["1", "0", "-1"], (None, "split")),
        (["1", "0", None], (None, "split")),
        (["0", "0", None], ("0", "majority")),
        ([None, None, None], (None, "split")),
    ],
)
def test_majority_axis(values, expected):
    assert vs.majority_axis(values) == expected


def test_value_mapping():
    assert [vs.label_value(x) for x in vs.LABELS] == [1, -1, 0, 0, None]
    assert vs.label_value(None) is None
    assert vs.axis_number(float("nan")) is None  # an all-split pandas column
    assert [vs.axis_number(x) for x in ("-1", "0", "1", "n/a", None)] == [
        -1,
        0,
        1,
        None,
        None,
    ]


# ---------------------------------------------------------------- indices ----


def test_b_worked_examples():
    # 3 pro, 1 con, 1 neutral, 1 mixed: (3 - 1) / (3 + 1 + 2 * 2) = 0.25
    labels = ["pro"] * 3 + ["con", "neutral", "mixed", "no_argument", None]
    c = vs.counts(labels)
    assert c == {
        "n_pro": 3,
        "n_con": 1,
        "n_mixed": 1,
        "n_neutral": 1,
        "n_noarg": 1,
        "n_split": 1,
        "n_counted": 6,
    }
    assert vs.b_of_labels(labels) == pytest.approx(0.25)
    assert vs.b_of_labels(["con", "con"]) == -1.0
    assert vs.b_of_labels(["neutral", "mixed"]) == 0.0
    assert vs.b_of_labels(["no_argument"] * 4) is None  # all no_argument
    assert vs.b_of_labels([None, None]) is None  # n_counted 0
    assert vs.b_of_labels([]) is None
    assert vs.b_index(0, 0, 0, 0) is None


def test_b_star_zero_na_split():
    assert vs.b_star(0.5, -1) == -0.5
    assert vs.b_star(0.5, 0) == 0.0  # 0 counts
    assert str(vs.b_star(-0.5, 0)) == "0.0"  # no negative zero
    assert vs.b_star(0.5, vs.axis_number("n/a")) is None
    assert vs.b_star(0.5, vs.axis_number(None)) is None  # split
    assert vs.b_star(None, 1) is None
    assert vs.scale_interval(-0.2, 0.4, -1) == (-0.4, 0.2)
    assert vs.scale_interval(-0.2, 0.4, 0) == (0.0, 0.0)
    assert vs.scale_interval(-0.2, 0.4, None) == (None, None)


def test_bootstrap_is_seeded_and_brackets_b():
    labels = ["pro"] * 6 + ["con"] * 2 + ["neutral"] * 3 + ["no_argument"]
    a = vs.bootstrap_b(labels, n=500, seed=0)
    assert a == vs.bootstrap_b(labels, n=500, seed=0)
    assert a[0] <= vs.b_of_labels(labels) <= a[1]
    assert vs.bootstrap_b(["no_argument", None]) == (None, None)
    assert vs.bootstrap_b(["pro"] * 4) == (1.0, 1.0)


def test_period_mean_skips_thin_and_null():
    assert vs.period_mean([0.5, None, -0.1, 0.9], [False, False, False, True]) == (
        pytest.approx(0.2),
        2,
    )
    assert vs.period_mean([None], [False]) == (None, 0)


# ------------------------------------------------------------------- keys ----


def test_keys_are_deterministic_and_distinct():
    k = vs.stance_key("a1", "638", "m", 0)
    assert k == vs.stance_key("a1", "638", "m", 0) and len(k) == 64
    assert (
        len(
            {
                k,
                vs.stance_key("a1", "638", "m", 1),
                vs.stance_key("a1", "639", "m", 0),
                vs.stance_key("a1", "638", "n", 0),
                vs.axes_key("638", "m"),
            }
        )
        == 5
    )
    # Unit ids are a list: ("a1", "638") never collides with ("a16", "38").
    assert vs.stance_key("a1", "638", "m") != vs.stance_key("a16", "38", "m")


# ----------------------------------------------------------------- checks ----


@pytest.mark.parametrize(
    ("recs", "expected"),
    [
        (("yes", "yes", "no"), 1),
        (("no", "no", "yes"), -1),
        (("yes", "yes", "free"), 0),
        (("no", "no", "no"), 0),
        (("yes", "no", "no"), 0),
    ],
)
def test_party_rule(recs, expected):
    assert vs.party_rule(*recs) == expected


def brute_spearman(x, y):
    rx, ry = vs.midranks(x), vs.midranks(y)

    def rho(a, b):
        return float(np.corrcoef(a, b)[0, 1])

    obs = rho(rx, ry)
    perms = [rho(rx, ry[list(p)]) for p in itertools.permutations(range(len(ry)))]
    return obs, float(np.mean(np.abs(perms) >= abs(obs) - 1e-12))


@pytest.mark.parametrize(
    ("x", "y"),
    [
        ([1, 2, 3, 4, 5, 6], [2, 1, 4, 3, 6, 5]),
        (
            [0.3, -0.1, 0.5, 0.2, 0.0, 0.9, -0.4],
            [5, -3, 12, 2, 2, 20, -9],
        ),  # a tie in y
        ([1, 2, 3, 4, 5], [5, 4, 3, 2, 1]),
    ],
)
def test_spearman_exact_matches_enumeration(x, y):
    rho, p = vs.spearman_exact(x, y)
    rho_b, p_b = brute_spearman(x, y)
    assert rho == pytest.approx(rho_b) and p == pytest.approx(p_b)


def test_systematic_sample_is_seeded_and_stratified():
    import pandas as pd

    f = pd.DataFrame({"g": ["a"] * 60 + ["b"] * 40, "i": range(100)})
    s = vs.systematic_sample(f, ["g"], 10, seed=0)
    assert len(s) == 10 and s["i"].is_unique
    assert s["g"].value_counts().to_dict() == {"a": 6, "b": 4}
    assert s.equals(vs.systematic_sample(f, ["g"], 10, seed=0))


# --------------------------------------------------------------- fixtures ----


def test_fixtures_two_per_label_five_per_language():
    cases = json.loads(FIXTURES.read_text())["cases"]
    assert len(cases) == 10
    assert sorted(c["expected"] for c in cases) == sorted(list(vs.LABELS) * 2)
    assert sorted(c["language"] for c in cases) == ["de"] * 5 + ["fr"] * 5
    for label in vs.LABELS:
        assert {c["language"] for c in cases if c["expected"] == label} == {"de", "fr"}


# ------------------------------------------------------- endpoint client ----


def _model_with(tmp_path, handler, retries=2):
    import asyncio

    import httpx

    from mediapos import entity_run as er

    ep = er.Endpoint(
        "https://example.invalid/v1/chat/completions",
        "VS_TEST_KEY",
        retries=retries,
        backoff=0.0,
    )
    import os

    os.environ["VS_TEST_KEY"] = "x"
    m = er.Model(
        "lab/model-x",
        er.Budget(float("inf"), 0.0),
        work=tmp_path,
        concurrency=2,
        endpoint=ep,
    )
    asyncio.run(m.http.aclose())
    m.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return m


def test_endpoint_retries_then_caches(tmp_path):
    import asyncio

    import httpx

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return httpx.Response(429, json={"error": "slow down"})
        return httpx.Response(
            200,
            json={
                "model": "lab/model-x-served",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": '{"label": "pro"}',
                            "reasoning_content": "secret",
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 7,
                    "completion_tokens_details": {"reasoning_tokens": 5},
                },
            },
        )

    m = _model_with(tmp_path, handler)
    reply = asyncio.run(
        m.ask("sys", "user", schema={"type": "object"}, max_tokens=50, key="k1")
    )
    assert reply.text == '{"label": "pro"}' and reply.finished and reply.cost == 0.0
    assert len(calls) == 2 and m.retry_status == {"429": 1}
    body = calls[-1]
    assert "provider" not in body and "reasoning" not in body
    assert body["response_format"]["type"] == "json_schema" and body["temperature"] == 0
    row = m.rows["k1"]
    assert row["served_model"] == "lab/model-x-served" and row["reasoning_tokens"] == 5
    assert "secret" not in json.dumps(row)  # reasoning text never stored
    # Cached: a second ask sends nothing.
    asyncio.run(
        m.ask("sys", "user", schema={"type": "object"}, max_tokens=50, key="k1")
    )
    assert len(calls) == 2


def test_endpoint_failure_is_not_written(tmp_path):
    import asyncio

    import httpx

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    m = _model_with(tmp_path, handler, retries=1)
    with pytest.raises(RuntimeError):
        asyncio.run(m.ask("sys", "user", key="k2"))
    assert "k2" not in m.rows and not m.path.exists()

    def bad_request(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "response_format not supported"})

    m = _model_with(tmp_path, bad_request, retries=5)
    with pytest.raises(RuntimeError, match="refused"):
        asyncio.run(m.ask("sys", "user", key="k3"))
    assert m.retry_status == {"400": 1}


def test_rate_limiter_spaces_requests_across_models():
    import asyncio
    import time

    from mediapos.entity_run import RateLimiter

    lim = RateLimiter(rpm=600)  # 0.1 s apart

    async def go():
        starts = []

        async def one():
            await lim.wait()
            starts.append(time.monotonic())

        await asyncio.gather(*(one() for _ in range(4)))
        return sorted(starts)

    s = asyncio.run(go())
    assert all(b - a >= 0.095 for a, b in zip(s, s[1:], strict=False))


def test_call_cut_by_a_lower_cap_is_asked_again(tmp_path):
    import asyncio

    import httpx

    n = []

    def handler(request: httpx.Request) -> httpx.Response:
        n.append(1)
        body = json.loads(request.content)
        cut = body["max_tokens"] < 100
        usage = {
            "prompt_tokens": 1,
            "completion_tokens": body["max_tokens"] if cut else 20,
        }
        content = "" if cut else '{"label": "con"}'
        choice = {
            "finish_reason": "length" if cut else "stop",
            "message": {"content": content},
        }
        return httpx.Response(
            200, json={"model": "m", "usage": usage, "choices": [choice]}
        )

    m = _model_with(tmp_path, handler)
    asyncio.run(m.ask("s", "u", max_tokens=50, key="k"))
    assert m.rows["k"]["finish_reason"] == "length"
    asyncio.run(m.ask("s", "u", max_tokens=50, key="k"))  # same cap: cached
    assert len(n) == 1
    asyncio.run(m.ask("s", "u", max_tokens=500, key="k"))  # higher cap: asked again
    assert len(n) == 2 and m.rows["k"]["finish_reason"] == "stop"
    from mediapos.entity_run import read_cache

    rows, _ = read_cache(m.path)
    assert (
        len(rows) == 2 and {r["key"]: r for r in rows}["k"]["finish_reason"] == "stop"
    )
