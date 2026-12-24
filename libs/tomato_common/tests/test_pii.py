import io

import orjson
import pytest
import structlog
from hypothesis import given
from hypothesis import strategies as st

from tomato_common.logging import configure_logging
from tomato_common.pii import PiiRedactor, PiiType, redact_text, verhoeff_is_valid


def _aadhaar(first_eleven: str) -> str:
    """A 12-digit Aadhaar-shaped number whose Verhoeff check digit is correct."""
    return next(
        f"{first_eleven}{d}" for d in "0123456789" if verhoeff_is_valid(f"{first_eleven}{d}")
    )


VALID_AADHAAR = _aadhaar("23456789012")
INVALID_AADHAAR = VALID_AADHAAR[:-1] + str((int(VALID_AADHAAR[-1]) + 1) % 10)


@pytest.mark.parametrize(
    "phone",
    [
        "9876543210",
        "+91 98765 43210",
        "+91-98765-43210",
        "09876543210",
        "91 9876543210",
        "+919876543210",
        "98765-43210",
    ],
)
def test_indian_mobile_numbers_are_redacted(phone: str) -> None:
    assert redact_text(f"Call me on {phone} today.") == "Call me on [PHONE_1] today."


def test_an_underscore_does_not_shield_a_number() -> None:
    assert redact_text("user_9876543210") == "user_[PHONE_1]"


@pytest.mark.parametrize(
    "text",
    [
        "1234567890",
        "ORD-9876543210",
        "98765432101234",
        "invoice 59876543210",
        "id9876543210",
        "price 9,876,543,210",
    ],
)
def test_numbers_that_are_not_mobile_numbers_are_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "layout",
    ["{a}{b}{c}", "{a} {b} {c}", "{a}-{b}-{c}"],
    ids=["plain", "spaces", "hyphens"],
)
def test_aadhaar_with_a_valid_checksum_is_redacted(layout: str) -> None:
    number = layout.format(a=VALID_AADHAAR[:4], b=VALID_AADHAAR[4:8], c=VALID_AADHAAR[8:])

    assert redact_text(f"Aadhaar {number}") == "Aadhaar [AADHAAR_1]"


def test_aadhaar_shaped_number_with_a_bad_checksum_is_left_alone() -> None:
    assert redact_text(f"ref {INVALID_AADHAAR}") == f"ref {INVALID_AADHAAR}"


def test_aadhaar_starting_with_zero_or_one_is_not_an_aadhaar() -> None:
    assert redact_text("ref 123456789012") == "ref 123456789012"


def test_twelve_digit_country_code_and_mobile_number_is_a_phone() -> None:
    redactor = PiiRedactor()

    text = redactor.redact("919876543210")

    expected = "[AADHAAR_1]" if verhoeff_is_valid("919876543210") else "[PHONE_1]"
    assert text == expected


@pytest.mark.parametrize("pan", ["ABCPE1234F", "abcpe1234f", "AAACT1234Z"])
def test_pan_with_a_valid_holder_type_is_redacted(pan: str) -> None:
    assert redact_text(f"PAN: {pan}.") == "PAN: [PAN_1]."


@pytest.mark.parametrize("text", ["ABCDE1234F", "XABCPE1234F", "ABCPE1234FX", "ABCPE12345"])
def test_pan_shaped_text_that_is_not_a_pan_is_left_alone(text: str) -> None:
    assert redact_text(text) == text


@pytest.mark.parametrize(
    "email",
    ["asha@example.com", "asha.k+orders@mail.example.co.in", "A_SHA-1@Sub.Example.IN"],
)
def test_emails_are_redacted(email: str) -> None:
    assert redact_text(f"Mail {email}, thanks") == "Mail [EMAIL_1], thanks"


def test_same_value_written_differently_keeps_one_placeholder() -> None:
    redactor = PiiRedactor()

    first = redactor.redact("my number is 98765 43210")
    second = redactor.redact("again: +91-9876543210, and ASHA@example.com or asha@example.com")

    assert first == "my number is [PHONE_1]"
    assert second == "again: [PHONE_1], and [EMAIL_1] or [EMAIL_1]"
    assert redactor.counts == {PiiType.PHONE: 1, PiiType.EMAIL: 1}


def test_different_values_are_numbered_by_first_appearance() -> None:
    redactor = PiiRedactor()

    text = redactor.redact("9876543210 then 9123456789 then 9876543210")

    assert text == "[PHONE_1] then [PHONE_2] then [PHONE_1]"
    assert redactor.counts == {PiiType.PHONE: 2}


def test_numbering_is_the_same_on_every_run() -> None:
    text = f"Aadhaar {VALID_AADHAAR}, mail a@b.co, phone 9876543210, PAN ABCPE1234F"

    assert redact_text(text) == redact_text(text)
    assert redact_text(text) == "Aadhaar [AADHAAR_1], mail [EMAIL_1], phone [PHONE_1], PAN [PAN_1]"


def test_devanagari_digits_are_redacted_and_the_original_span_replaced() -> None:
    assert redact_text("मेरा नंबर ९८७६५४३२१० है") == "मेरा नंबर [PHONE_1] है"


def test_text_without_personal_data_is_returned_unchanged() -> None:
    redactor = PiiRedactor()

    assert redactor.redact("Where is my order ORD-4521?") == "Where is my order ORD-4521?"
    assert redactor.counts == {}


def test_redaction_is_idempotent_on_placeholders() -> None:
    once = redact_text(f"9876543210 {VALID_AADHAAR} ABCPE1234F a@b.co")

    assert redact_text(once) == once


@given(st.text(max_size=200))
def test_redacting_twice_changes_nothing_more(text: str) -> None:
    once = redact_text(text)

    assert redact_text(once) == once


@given(
    prefix=st.sampled_from(["", "+91 ", "+91-", "0", "91 "]),
    first=st.sampled_from("6789"),
    rest=st.text(alphabet="0123456789", min_size=9, max_size=9),
    before=st.text(alphabet=st.characters(categories=["Zs", "P"]), max_size=5),
    after=st.text(alphabet=st.characters(categories=["Zs"]), max_size=5),
)
def test_any_mobile_number_between_spaces_or_punctuation_is_redacted(
    prefix: str, first: str, rest: str, before: str, after: str
) -> None:
    text = f"x {before}{prefix}{first}{rest}{after} y"

    assert first + rest not in redact_text(text)


@given(st.text(alphabet=st.characters(exclude_categories=["Nd"], exclude_characters="@")))
def test_text_without_digits_or_at_signs_is_unchanged(text: str) -> None:
    assert redact_text(text) == text


def test_verhoeff_accepts_known_valid_numbers_and_rejects_a_changed_digit() -> None:
    assert verhoeff_is_valid("2363")
    assert not verhoeff_is_valid("2364")
    assert verhoeff_is_valid(VALID_AADHAAR)
    assert not verhoeff_is_valid(INVALID_AADHAAR)


def test_log_lines_never_carry_personal_data() -> None:
    configure_logging("INFO", json_output=True)
    sink = io.BytesIO()
    structlog.configure(logger_factory=structlog.BytesLoggerFactory(sink))
    logger = structlog.get_logger("test")
    try:
        raise ValueError("provider said: bad input 'call 9876543210'")
    except ValueError:
        logger.exception(
            "provider_error for asha@example.com",
            detail={"messages": [{"content": f"aadhaar {VALID_AADHAAR}"}]},
            pan="ABCPE1234F",
            attempts=3,
        )
    structlog.reset_defaults()

    record = orjson.loads(sink.getvalue())
    rendered = sink.getvalue().decode()
    for raw in ("9876543210", "asha@example.com", VALID_AADHAAR, "ABCPE1234F"):
        assert raw not in rendered
    assert record["event"] == "provider_error for [EMAIL_1]"
    assert record["detail"] == {"messages": [{"content": "aadhaar [AADHAAR_1]"}]}
    assert record["pan"] == "[PAN_1]"
    assert record["attempts"] == 3
    assert "[PHONE_1]" in record["exception"]
