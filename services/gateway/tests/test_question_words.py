import json
from pathlib import Path

import pytest

from tomato_gateway.question_words import MAX_QUESTION_CHARS, telling_words

PAIRS = json.loads((Path(__file__).parent / "data" / "question_pairs.json").read_text("utf-8"))


@pytest.mark.parametrize(("first", "second"), PAIRS["reworded"])
def test_reworded_question_has_the_same_telling_words(first: str, second: str) -> None:
    assert telling_words(first) == telling_words(second) is not None


@pytest.mark.parametrize(("first", "second"), PAIRS["look_alikes"])
def test_look_alike_question_has_other_telling_words(first: str, second: str) -> None:
    assert telling_words(first) != telling_words(second)


@pytest.mark.parametrize("text", ["", "  ?!", "Hi", "thanks", "x" * (MAX_QUESTION_CHARS + 1)])
def test_text_without_a_comparable_question_has_none(text: str) -> None:
    assert telling_words(text) is None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Refund ₹1,000", "refund ₹1000"),
        ("मेरा ऑर्डर ४५२१", "मेरा ऑर्डर 4521"),
        ("Don’t cancel it", "do not cancel it"),  # noqa: RUF001 - a typed apostrophe
        ("Where is my order?", "where is my orders..."),
    ],
    ids=["thousands", "hindi-digits", "apostrophe", "case-plural-punctuation"],
)
def test_the_same_words_written_differently_are_equal(first: str, second: str) -> None:
    assert telling_words(first) == telling_words(second)


@pytest.mark.parametrize(
    "marker", ["[PHONE_1]", "ORD-4521", "4521", "asha@example.com", "नहीं", "never"]
)
def test_a_detail_or_negation_is_never_dropped(marker: str) -> None:
    assert telling_words(f"call {marker} about my order") != telling_words("call about my order")
