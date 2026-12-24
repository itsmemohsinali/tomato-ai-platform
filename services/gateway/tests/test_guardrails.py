from collections.abc import Callable

import orjson
import pytest
from jsonschema import Draft202012Validator

from tomato_common.json_schema import compiled_validator
from tomato_common.pii import PiiRedactor, PiiType
from tomato_gateway.errors import InvalidRequestError
from tomato_gateway.guardrails import redact_request
from tomato_gateway.schema_guard import (
    MAX_REPAIR_ERRORS,
    OutputKind,
    check_output,
    output_requirement,
    repair_request,
)
from tomato_gateway.schemas import ChatCompletionRequest
from tomato_gateway.topics import TopicMatcher, find_blocked_topic, normalise_text, topic_matcher

MakeRequest = Callable[..., ChatCompletionRequest]
ORDER_SCHEMA = {
    "type": "object",
    "properties": {
        "order_id": {"type": "string"},
        "amount": {"type": "integer"},
        "items": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["order_id", "amount"],
    "additionalProperties": False,
}


def _json_schema_request(make_request: MakeRequest, schema: object) -> ChatCompletionRequest:
    return make_request(
        response_format={"type": "json_schema", "json_schema": {"name": "order", "schema": schema}}
    )


# Personal data in requests


def test_every_forwarded_text_field_is_redacted(make_request: MakeRequest) -> None:
    request = make_request(
        messages=[
            {"role": "system", "content": "Support for asha@example.com"},
            {"role": "user", "content": "My number is 98765 43210"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "lookup",
                            "arguments": '{"phone": "9876543210", "pan": "ABCPE1234F"}',
                        },
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "Customer +91-9123456789"},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Mail me at asha@example.com"},
                    {"type": "image_url", "image_url": {"url": "https://img.test/9876543210.png"}},
                ],
            },
        ],
        user="asha@example.com",
        metadata={"customer": "9876543210", "tier": 3},
    )
    redactor = PiiRedactor()

    redacted = redact_request(request, redactor)

    messages = redacted.messages
    assert messages[0].content == "Support for [EMAIL_1]"
    assert messages[1].content == "My number is [PHONE_1]"
    assert messages[2].tool_calls is not None
    assert orjson.loads(messages[2].tool_calls[0].function.arguments) == {
        "phone": "[PHONE_1]",
        "pan": "[PAN_1]",
    }
    assert messages[3].content == "Customer [PHONE_2]"
    assert messages[4].content == [
        {"type": "text", "text": "Mail me at [EMAIL_1]"},
        {"type": "image_url", "image_url": {"url": "https://img.test/9876543210.png"}},
    ]
    assert redacted.provider_payload()["user"] == "[EMAIL_1]"
    assert redacted.provider_payload()["metadata"] == {"customer": "[PHONE_1]", "tier": 3}
    assert redactor.counts == {PiiType.EMAIL: 1, PiiType.PHONE: 2, PiiType.PAN: 1}


def test_a_phone_number_written_as_a_json_number_keeps_the_arguments_valid_json(
    make_request: MakeRequest,
) -> None:
    request = make_request(
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "call",
                            "arguments": '{"phone": 9876543210, "count": 2, "ok": true}',
                        },
                    }
                ],
            }
        ]
    )

    redacted = redact_request(request, PiiRedactor())

    calls = redacted.messages[0].tool_calls
    assert calls is not None
    assert orjson.loads(calls[0].function.arguments) == {
        "phone": "[PHONE_1]",
        "count": 2,
        "ok": True,
    }


def test_tool_arguments_that_are_not_json_are_redacted_as_text(make_request: MakeRequest) -> None:
    request = make_request(
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {
                        "id": "c",
                        "type": "function",
                        "function": {"name": "f", "arguments": "phone=9876543210"},
                    }
                ],
            }
        ]
    )

    calls = redact_request(request, PiiRedactor()).messages[0].tool_calls

    assert calls is not None
    assert calls[0].function.arguments == "phone=[PHONE_1]"


def test_tool_definitions_are_not_changed(make_request: MakeRequest) -> None:
    tools = [
        {
            "type": "function",
            "function": {"name": "call", "description": "Dial 9876543210 for help"},
        }
    ]
    request = make_request(tools=tools)

    redacted = redact_request(request, PiiRedactor())

    assert redacted.tools == request.tools


def test_a_request_without_personal_data_is_unchanged(make_request: MakeRequest) -> None:
    request = make_request()
    redactor = PiiRedactor()

    assert redact_request(request, redactor) == request
    assert redactor.counts == {}


def test_the_same_conversation_redacts_the_same_way_on_every_turn(
    make_request: MakeRequest,
) -> None:
    first_turn = [{"role": "user", "content": "I am 9876543210, mail a@b.co"}]
    second_turn = [
        *first_turn,
        {"role": "assistant", "content": "Noted [PHONE_1]."},
        {"role": "user", "content": "Also 9123456789"},
    ]

    first = redact_request(make_request(messages=first_turn), PiiRedactor())
    second = redact_request(make_request(messages=second_turn), PiiRedactor())

    assert second.messages[0] == first.messages[0]
    assert second.messages[2].content == "Also [PHONE_2]"


# Blocked topics


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Tell me about POLITICS!", "Politics"),
        ("what do you think of elections", "election"),
        ("Is crypto-trading safe?", "crypto trading"),
        ("best   crypto\ntrading app", "crypto trading"),
    ],
)
def test_topics_are_matched_regardless_of_case_punctuation_and_plurals(
    text: str, expected: str
) -> None:
    matcher = TopicMatcher(["Politics", "election", "crypto trading"])

    assert matcher.find([text]) == expected


@pytest.mark.parametrize(
    "text", ["Let's start the order", "I love the artistic menu", "cryptography class", ""]
)
def test_topics_only_match_whole_words(text: str) -> None:
    assert TopicMatcher(["art", "crypto"]).find([text]) is None


def test_hindi_topics_are_matched_as_whole_words() -> None:
    matcher = TopicMatcher(["राजनीति"])

    assert matcher.find(["मुझे राजनीति के बारे में बताओ।"]) == "राजनीति"
    assert matcher.find(["राजनीतिक दल"]) is None


def test_normalised_text_folds_case_digits_and_separators() -> None:
    assert normalise_text("  Hello,   WORLD! ९८ ") == "hello world 98"
    assert normalise_text("राजनीति।") == "राजनीति"


def test_a_matcher_without_topics_matches_nothing() -> None:
    assert TopicMatcher([" ", "!!"]).find(["anything at all"]) is None


def test_only_user_turns_are_checked(make_request: MakeRequest) -> None:
    request = make_request(
        messages=[
            {"role": "system", "content": "Never discuss politics."},
            {"role": "assistant", "content": "I cannot talk about politics."},
            {"role": "user", "content": "Where is my order?"},
        ]
    )

    assert find_blocked_topic(request, ("politics",)) is None


def test_a_topic_in_any_user_turn_or_text_part_is_found(make_request: MakeRequest) -> None:
    request = make_request(
        messages=[
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello"},
            {"role": "user", "content": [{"type": "text", "text": "Thoughts on Politics?"}]},
        ]
    )

    assert find_blocked_topic(request, ("politics",)) == "politics"


def test_a_team_without_topics_never_blocks(make_request: MakeRequest) -> None:
    assert find_blocked_topic(make_request(), ()) is None


def test_the_matcher_is_built_once_per_topic_list() -> None:
    topic_matcher.cache_clear()

    first = topic_matcher(("politics", "cricket"))
    again = topic_matcher(("politics", "cricket"))
    changed = topic_matcher(("politics",))

    assert first is again
    assert changed is not first
    assert topic_matcher.cache_info().maxsize == 1_024


# JSON output


def test_requests_without_json_output_have_no_requirement(make_request: MakeRequest) -> None:
    assert output_requirement(make_request()) is None
    assert output_requirement(make_request(response_format={"type": "text"})) is None


def test_json_object_and_json_schema_formats_are_recognised(make_request: MakeRequest) -> None:
    json_object = output_requirement(make_request(response_format={"type": "json_object"}))
    json_schema = output_requirement(_json_schema_request(make_request, ORDER_SCHEMA))

    assert json_object is not None
    assert json_object.kind is OutputKind.JSON_OBJECT
    assert json_object.validator is None
    assert json_schema is not None
    assert json_schema.kind is OutputKind.JSON_SCHEMA
    assert json_schema.validator is not None
    assert json_schema.validator.schema == ORDER_SCHEMA


@pytest.mark.parametrize(
    "response_format",
    [
        {"type": "json_schema", "json_schema": {"name": "x"}},
        {"type": "json_schema", "json_schema": {"name": "x", "schema": "object"}},
        {"type": "json_schema", "json_schema": {"name": "x", "schema": {"type": "nonsense"}}},
        {
            "type": "json_schema",
            "json_schema": {"name": "x", "schema": {"$ref": "https://evil.test/schema.json"}},
        },
    ],
    ids=["missing", "not_an_object", "invalid_schema", "remote_ref"],
)
def test_a_broken_schema_is_refused_before_any_provider_call(
    make_request: MakeRequest, response_format: dict[str, object]
) -> None:
    with pytest.raises(InvalidRequestError) as raised:
        output_requirement(make_request(response_format=response_format))

    assert raised.value.param == "response_format"


def test_a_local_ref_is_allowed(make_request: MakeRequest) -> None:
    schema = {
        "$defs": {"id": {"type": "string"}},
        "type": "object",
        "properties": {"order_id": {"$ref": "#/$defs/id"}},
    }
    requirement = output_requirement(_json_schema_request(make_request, schema))

    assert requirement is not None
    assert check_output(requirement, '{"order_id": 5}').errors == (
        "$.order_id: 5 is not of type 'string'",
    )


def test_a_valid_answer_passes_unchanged(make_request: MakeRequest) -> None:
    requirement = output_requirement(_json_schema_request(make_request, ORDER_SCHEMA))
    assert requirement is not None
    answer = '{"order_id": "ORD-4521", "amount": 250}'

    check = check_output(requirement, answer)

    assert check.is_valid
    assert check.content == answer
    assert check.errors == ()


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ('{"order_id": "A", "amount": "250"}', "$.amount: '250' is not of type 'integer'"),
        ('{"order_id": "A"}', "$: 'amount' is a required property"),
        (
            '{"order_id": "A", "amount": 1, "extra": true}',
            "$: Additional properties are not allowed ('extra' was unexpected)",
        ),
        (
            '{"order_id": "A", "amount": 1, "items": ["x", 2]}',
            "$.items[1]: 2 is not of type 'string'",
        ),
    ],
)
def test_schema_errors_name_their_json_path(
    make_request: MakeRequest, answer: str, error: str
) -> None:
    requirement = output_requirement(_json_schema_request(make_request, ORDER_SCHEMA))
    assert requirement is not None

    check = check_output(requirement, answer)

    assert not check.is_valid
    assert check.errors == (error,)


def test_plain_text_is_not_valid_json(make_request: MakeRequest) -> None:
    requirement = output_requirement(make_request(response_format={"type": "json_object"}))
    assert requirement is not None

    check = check_output(requirement, "Sure! Here is your order.")

    assert not check.is_valid
    assert check.errors[0].startswith("The reply is not valid JSON")


def test_json_object_needs_an_object_at_the_top_level(make_request: MakeRequest) -> None:
    requirement = output_requirement(make_request(response_format={"type": "json_object"}))
    assert requirement is not None

    assert check_output(requirement, '{"a": 1}').is_valid
    assert check_output(requirement, "[1, 2]").errors == (
        "$: the top level must be a JSON object.",
    )


@pytest.mark.parametrize(
    "fenced",
    [
        '```json\n{"order_id": "A", "amount": 1}\n```',
        '  ```\n{"order_id": "A", "amount": 1}```  ',
    ],
)
def test_one_surrounding_code_fence_is_removed(make_request: MakeRequest, fenced: str) -> None:
    requirement = output_requirement(_json_schema_request(make_request, ORDER_SCHEMA))
    assert requirement is not None

    check = check_output(requirement, fenced)

    assert check.is_valid
    assert check.content == '{"order_id": "A", "amount": 1}'


def test_errors_are_capped_for_a_huge_invalid_answer(make_request: MakeRequest) -> None:
    schema = {"type": "array", "items": {"type": "integer"}}
    requirement = output_requirement(_json_schema_request(make_request, schema))
    assert requirement is not None

    check = check_output(requirement, orjson.dumps(["x"] * 500).decode())

    assert len(check.errors) == MAX_REPAIR_ERRORS


def test_each_schema_is_compiled_once_whatever_its_key_order(make_request: MakeRequest) -> None:
    compiled_validator.cache_clear()
    reordered = dict(reversed(list(ORDER_SCHEMA.items())))

    first = output_requirement(_json_schema_request(make_request, ORDER_SCHEMA))
    second = output_requirement(_json_schema_request(make_request, reordered))

    assert first is not None
    assert second is not None
    assert first.validator is second.validator
    assert isinstance(first.validator, Draft202012Validator)
    assert compiled_validator.cache_info().misses == 1


def test_the_repair_request_shows_the_invalid_answer_and_its_errors(
    make_request: MakeRequest,
) -> None:
    request = _json_schema_request(make_request, ORDER_SCHEMA).model_copy(
        update={"temperature": 0.9}
    )

    repair = repair_request(request, '{"order_id": 1}', ("$.order_id: 1 is not a string",))

    assert repair.messages[:-2] == request.messages
    assert repair.messages[-2].role == "assistant"
    assert repair.messages[-2].content == '{"order_id": 1}'
    assert repair.messages[-1].role == "user"
    assert isinstance(repair.messages[-1].content, str)
    assert "- $.order_id: 1 is not a string" in repair.messages[-1].content
    assert repair.temperature == 0
    assert (
        repair.provider_payload()["response_format"]
        == request.provider_payload()["response_format"]
    )
