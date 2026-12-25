import math

import pytest
from pydantic import ValidationError

from tomato_control.eval_scoring import Scorer, wilson_interval

DECISION = Scorer.parse({"type": "json_fields_match", "fields": ["decision", "amount_inr"]})


@pytest.mark.parametrize(
    ("output", "expected", "score"),
    [
        ("  Approve  the\nrefund ", "approve the refund", 1.0),
        ("approve", "deny", 0.0),
        ("42", 42, 1.0),
    ],
)
def test_exact_match_ignores_case_and_spacing(output: str, expected: object, score: float) -> None:
    assert Scorer.parse({"type": "exact_match"}).score(output, expected) == score


@pytest.mark.parametrize(
    ("output", "score"),
    [
        ('{"decision": "approve", "amount_inr": 150, "note": "x"}', 1.0),
        ('{"decision": "approve", "amount_inr": 151}', 0.0),
        ('{"decision": "approve"}', 0.0),
        ('{"decision": "approve", "amount_inr": "150"}', 0.0),
        ('["approve", 150]', 0.0),
        ("approve 150", 0.0),
    ],
    ids=[
        "extra-field-ok",
        "wrong-number",
        "missing-field",
        "number-as-text",
        "not-object",
        "not-json",
    ],
)
def test_json_fields_match(output: str, score: float) -> None:
    assert DECISION.score(output, {"decision": "approve", "amount_inr": 150}) == score


def test_json_fields_match_numbers_within_tolerance() -> None:
    scorer = Scorer.parse({"type": "json_fields_match", "fields": ["total"], "tolerance": 0.5})

    assert scorer.score('{"total": 10.4}', {"total": 10}) == 1.0
    assert scorer.score('{"total": 10.6}', {"total": 10}) == 0.0


def test_regex_and_numeric_tolerance() -> None:
    regex = Scorer.parse({"type": "regex", "pattern": r"refund(ed)? ₹\d+"})
    numeric = Scorer.parse({"type": "numeric_tolerance", "tolerance": 1})

    assert regex.score("We refunded ₹250.", None) == 1.0
    assert regex.score("No refund.", None) == 0.0
    assert numeric.score("About 41.5 rupees", 42) == 1.0
    assert numeric.score("About 40 rupees", "42") == 0.0
    assert numeric.score("No number here", 42) == 0.0
    assert numeric.score("41", None) == 0.0


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "llm_judge"},
        {"type": "json_fields_match", "fields": []},
        {"type": "regex", "pattern": "(unclosed"},
        {"type": "numeric_tolerance", "tolerance": -1},
    ],
)
def test_invalid_scorers_are_refused(raw: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Scorer.parse(raw)


def test_wilson_interval_at_the_edges_and_middle() -> None:
    none_low, none_high = wilson_interval(0, 30)
    all_low, all_high = wilson_interval(30, 30)
    half_low, half_high = wilson_interval(15, 30)

    assert none_low == 0.0 and math.isclose(none_high, 0.1135, abs_tol=1e-4)
    assert all_high == 1.0 and math.isclose(all_low, 0.8865, abs_tol=1e-4)
    assert math.isclose(half_low, 0.3315, abs_tol=1e-4)
    assert math.isclose(half_high, 0.6685, abs_tol=1e-4)
    assert wilson_interval(0, 0) == (0.0, 1.0)
