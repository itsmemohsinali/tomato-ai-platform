from collections.abc import Callable
from typing import Any

import pytest
from openai.types.chat import ChatCompletion, ChatCompletionChunk

from tomato_common.projection import CachePolicy, DeploymentConfig, RoutePolicy, RoutingStrategy
from tomato_gateway.accounting import MeteredUsage
from tomato_gateway.cache_rules import (
    AnswerRecorder,
    BypassReason,
    CachedAnswer,
    Question,
    bypass_reason,
    cache_keys,
    completion_chunks,
    exact_key,
    wants_no_cache,
)
from tomato_gateway.schemas import ChatCompletionRequest, TokenUsage

MakeRequest = Callable[..., ChatCompletionRequest]
USAGE = TokenUsage(prompt_tokens=12, completion_tokens=5)
METERED = MeteredUsage(USAGE, cost_micro_inr=1_234, is_estimated=False)
ANSWER = CachedAnswer(
    model="gpt-4.1-mini",
    provider="openai",
    content="Your order 4521 is on its way and arrives in ten minutes.",
    usage=USAGE,
    cost_micro_inr=1_234,
)


def _bypass(request: ChatCompletionRequest, policy: CachePolicy | None = None) -> str | None:
    return bypass_reason(request, policy or CachePolicy(), no_cache=False, chaos=False)


def _key(request: ChatCompletionRequest, **context: Any) -> str:
    return exact_key(
        context.get("team_id", "team-1"),
        context.get("route", "default"),
        context.get("policy", RoutePolicy()),
        request,
    )


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        (
            {"tools": [{"type": "function", "function": {"name": "get_order"}}]},
            BypassReason.TOOLS,
        ),
        ({"tool_choice": "none"}, BypassReason.TOOLS),
        (
            {
                "messages": [
                    {"role": "user", "content": "Where is it?"},
                    {
                        "role": "assistant",
                        "tool_calls": [
                            {"id": "c1", "function": {"name": "get_order", "arguments": "{}"}}
                        ],
                    },
                    {"role": "tool", "tool_call_id": "c1", "content": "{}"},
                ]
            },
            BypassReason.TOOLS,
        ),
        (
            {
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "What is this?"},
                            {"type": "image_url", "image_url": {"url": "https://x.test/a.png"}},
                        ],
                    }
                ]
            },
            BypassReason.NON_TEXT,
        ),
        ({"response_format": {"type": "json_object"}}, BypassReason.OUTPUT_SHAPING),
        ({"logprobs": True}, BypassReason.OUTPUT_SHAPING),
        ({"temperature": 0.31}, BypassReason.HIGH_TEMPERATURE),
    ],
    ids=["tools", "tool-choice", "tool-message", "image", "json", "logprobs", "temperature"],
)
def test_request_that_cannot_reuse_an_answer_is_bypassed(
    make_request: MakeRequest, fields: dict[str, Any], reason: BypassReason
) -> None:
    assert _bypass(make_request(**fields)) == reason


@pytest.mark.parametrize("fields", [{}, {"temperature": 0.3}, {"temperature": 0}])
def test_plain_request_with_unset_or_low_temperature_is_eligible(
    make_request: MakeRequest, fields: dict[str, Any]
) -> None:
    assert _bypass(make_request(**fields)) is None


def test_text_parts_alone_are_eligible(make_request: MakeRequest) -> None:
    request = make_request(
        messages=[{"role": "user", "content": [{"type": "text", "text": "Where is it?"}]}]
    )

    assert _bypass(request) is None


def test_route_that_allows_high_temperature_caches_it(make_request: MakeRequest) -> None:
    policy = CachePolicy(allow_high_temperature=True)

    assert _bypass(make_request(temperature=0.9), policy) is None


def test_disabled_route_bypasses_every_request(make_request: MakeRequest) -> None:
    assert _bypass(make_request(), CachePolicy(enabled=False)) == BypassReason.DISABLED


def test_no_cache_header_and_chaos_bypass(make_request: MakeRequest) -> None:
    request = make_request()
    policy = CachePolicy()

    assert (
        bypass_reason(request, policy, no_cache=True, chaos=False) == BypassReason.NO_CACHE_HEADER
    )
    assert bypass_reason(request, policy, no_cache=False, chaos=True) == BypassReason.CHAOS


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, False),
        ("", False),
        ("no-cache", True),
        ("No-Cache", True),
        ("max-age=0, no-cache", True),
        ("no-store", False),
    ],
)
def test_no_cache_header_values(value: str | None, *, expected: bool) -> None:
    assert wants_no_cache(value) is expected


def test_same_request_in_another_field_order_has_the_same_key() -> None:
    first = ChatCompletionRequest.model_validate_json(
        '{"model": "auto", "temperature": 0, "messages": [{"role": "user", "content": "Hi"}]}'
    )
    second = ChatCompletionRequest.model_validate_json(
        '{"messages": [{"content": "Hi", "role": "user"}], "temperature": 0.0, "model": "auto"}'
    )

    assert _key(first) == _key(second)


def test_streamed_and_non_streamed_requests_share_a_key(make_request: MakeRequest) -> None:
    streamed = make_request(stream=True, stream_options={"include_usage": True})

    assert _key(streamed) == _key(make_request())


def test_key_is_prefixed_by_the_team_for_isolation(make_request: MakeRequest) -> None:
    key = _key(make_request(), team_id="team-7")

    assert key.startswith("cache:x:{team-7}:")


@pytest.mark.parametrize(
    "change",
    [
        {"team_id": "team-2"},
        {"route": "support"},
        {"policy": RoutePolicy(strategy=RoutingStrategy.FASTEST)},
        {"policy": RoutePolicy(candidates=("openai/gpt-4.1-mini",))},
        {"policy": RoutePolicy(strict_model=True)},
    ],
    ids=["team", "route", "strategy", "candidates", "strict-model"],
)
def test_another_team_route_or_routing_has_another_key(
    make_request: MakeRequest, change: dict[str, Any]
) -> None:
    request = make_request()

    assert _key(request, **change) != _key(request)


@pytest.mark.parametrize(
    "fields",
    [
        {"model": "gpt-4.1-mini"},
        {"messages": [{"role": "user", "content": "Where is my refund?"}]},
        {
            "messages": [
                {"role": "system", "content": "Answer in Hindi."},
                {"role": "user", "content": "Where is my order?"},
            ]
        },
        {
            "messages": [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "Hello!"},
                {"role": "user", "content": "Where is my order?"},
            ]
        },
        {"temperature": 0.2},
        {"max_tokens": 50},
        {"seed": 7},
    ],
    ids=["model", "question", "system-prompt", "earlier-turn", "temperature", "max-tokens", "seed"],
)
def test_any_change_the_provider_would_see_gives_another_key(
    make_request: MakeRequest, fields: dict[str, Any]
) -> None:
    assert _key(make_request(**fields)) != _key(make_request())


def test_different_order_numbers_have_different_keys(make_request: MakeRequest) -> None:
    first = make_request(messages=[{"role": "user", "content": "Refund order 4521"}])
    second = make_request(messages=[{"role": "user", "content": "Refund order 4512"}])

    assert _key(first) != _key(second)


def test_completion_answer_is_kept(make_deployment: Callable[..., DeploymentConfig]) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    recorder.record_completion(_completion(ANSWER.content))

    answer = recorder.answer(_openai(make_deployment), METERED)

    assert answer == ANSWER


def test_streamed_answer_is_kept(make_deployment: Callable[..., DeploymentConfig]) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    for chunk in ANSWER.to_chunks("chatcmpl-1", 1, include_usage=True):
        recorder.record_chunk(chunk)

    assert recorder.answer(_openai(make_deployment), METERED) == ANSWER


@pytest.mark.parametrize(
    "body",
    [
        {"model": "m", "choices": [{"message": {"content": "Half an"}, "finish_reason": "length"}]},
        {
            "model": "m",
            "choices": [
                {
                    "message": {
                        "content": None,
                        "tool_calls": [
                            {"id": "c", "function": {"name": "get_order", "arguments": "{}"}}
                        ],
                    },
                    "finish_reason": "tool_calls",
                }
            ],
        },
        {"model": "m", "choices": [{"message": {"content": "  "}, "finish_reason": "stop"}]},
        {
            "model": "m",
            "choices": [{"message": {"refusal": "I can't help."}, "finish_reason": "stop"}],
        },
        {"model": "m", "choices": []},
    ],
    ids=["length", "tool-calls", "blank", "refusal", "no-choice"],
)
def test_incomplete_or_non_text_answers_are_not_kept(
    make_deployment: Callable[..., DeploymentConfig], body: dict[str, Any]
) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    recorder.record_completion(body)

    assert recorder.answer(_openai(make_deployment), METERED) is None


def test_stream_without_a_stop_chunk_is_not_kept(
    make_deployment: Callable[..., DeploymentConfig],
) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    recorder.record_chunk(_chunk({"role": "assistant", "content": "Your order"}))

    assert recorder.answer(_openai(make_deployment), METERED) is None


def test_streamed_tool_call_is_not_kept(make_deployment: Callable[..., DeploymentConfig]) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    recorder.record_chunk(_chunk({"tool_calls": [{"index": 0, "function": {"name": "get"}}]}))
    recorder.record_chunk(_chunk({}, "stop"))

    assert recorder.answer(_openai(make_deployment), METERED) is None


def test_answer_with_estimated_usage_is_not_kept(
    make_deployment: Callable[..., DeploymentConfig],
) -> None:
    recorder = AnswerRecorder(max_chars=1_000)
    recorder.record_completion(_completion("Done."))
    estimated = MeteredUsage(USAGE, cost_micro_inr=10, is_estimated=True)

    assert recorder.answer(_openai(make_deployment), estimated) is None


def test_answer_longer_than_the_cap_is_not_kept(
    make_deployment: Callable[..., DeploymentConfig],
) -> None:
    recorder = AnswerRecorder(max_chars=10)
    recorder.record_chunk(_chunk({"content": "0123456789"}))
    recorder.record_chunk(_chunk({"content": "x"}, "stop"))

    assert recorder.answer(_openai(make_deployment), METERED) is None


def test_cached_answer_survives_encoding() -> None:
    assert CachedAnswer.decode(ANSWER.encode()) == ANSWER


def test_cached_answer_replays_as_a_completion_the_openai_sdk_parses() -> None:
    completion = ChatCompletion.model_validate(ANSWER.to_completion("chatcmpl-9", 1_700_000_000))

    assert completion.id == "chatcmpl-9"
    assert completion.choices[0].message.content == ANSWER.content
    assert completion.choices[0].finish_reason == "stop"
    assert completion.usage is not None
    assert completion.usage.prompt_tokens == 12
    assert completion.usage.completion_tokens == 5


@pytest.mark.parametrize(
    "content",
    [
        ANSWER.content,
        "आपका ऑर्डर 4521 रास्ते में है और दस मिनट में पहुँचेगा। 🍕🛵 धन्यवाद!",
        "OneVeryLongWordWithoutAnySpacesThatIsLongerThanAGroup",
        "  leading and trailing spaces  ",
    ],
    ids=["english", "hindi-emoji", "one-long-word", "spaces"],
)
def test_replayed_chunks_rebuild_the_exact_answer(content: str) -> None:
    answer = ANSWER.model_copy(update={"content": content})

    chunks = [
        ChatCompletionChunk.model_validate(chunk)
        for chunk in answer.to_chunks("chatcmpl-9", 1, include_usage=False)
    ]

    assert "".join(chunk.choices[0].delta.content or "" for chunk in chunks) == content
    assert chunks[0].choices[0].delta.role == "assistant"
    assert chunks[-1].choices[0].finish_reason == "stop"
    assert {chunk.id for chunk in chunks} == {"chatcmpl-9"}


def test_replayed_stream_is_split_into_word_groups() -> None:
    chunks = list(ANSWER.to_chunks("chatcmpl-9", 1, include_usage=False))

    groups = [chunk["choices"][0]["delta"]["content"] for chunk in chunks[1:-1]]
    assert len(groups) > 1
    assert all(group[-1] == " " for group in groups[:-1])


def test_replayed_usage_chunk_only_when_asked() -> None:
    without = list(ANSWER.to_chunks("chatcmpl-9", 1, include_usage=False))
    with_usage = list(ANSWER.to_chunks("chatcmpl-9", 1, include_usage=True))

    assert all("usage" not in chunk for chunk in without)
    assert with_usage[-1]["choices"] == []
    assert with_usage[-1]["usage"]["total_tokens"] == 17


def _openai(make_deployment: Callable[..., DeploymentConfig]) -> DeploymentConfig:
    return make_deployment(id="openai/gpt-4.1-mini", provider="openai", model_id="gpt-4.1-mini")


def _completion(content: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "model": "gpt-4.1-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def _chunk(delta: dict[str, Any], finish_reason: str | None = None) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "model": "gpt-4.1-mini",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }


def test_completion_with_tool_calls_replays_as_valid_chunks() -> None:
    completion = {
        "model": "gpt-4.1-mini",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "get_order", "arguments": '{"id": "4521"}'},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
    }

    chunks = [
        ChatCompletionChunk.model_validate(chunk)
        for chunk in completion_chunks(completion, include_usage=True)
    ]

    calls = [
        call
        for chunk in chunks
        if chunk.choices
        for call in chunk.choices[0].delta.tool_calls or []
    ]
    assert [(call.index, call.id, call.function.name) for call in calls] == [  # type: ignore[union-attr]
        (0, "call_1", "get_order")
    ]
    assert [c.choices[0].finish_reason for c in chunks if c.choices][-1] == "tool_calls"
    assert chunks[-1].usage is not None
    assert chunks[-1].usage.total_tokens == 13


def _question(request: ChatCompletionRequest, policy: RoutePolicy | None = None) -> Question | None:
    return cache_keys("team-1", "default", policy or RoutePolicy(), request).question


def test_question_key_ignores_filler_words_but_the_exact_key_does_not(
    make_request: MakeRequest,
) -> None:
    first = make_request(messages=[{"role": "user", "content": "Where is my order?"}])
    second = make_request(messages=[{"role": "user", "content": "Hi, where's my order now?"}])
    first_question, second_question = _question(first), _question(second)

    assert first_question is not None
    assert second_question is not None
    assert first_question.key == second_question.key
    assert second_question.text == "Hi, where's my order now?"
    assert _key(first) != _key(second)


def test_question_in_text_parts_is_the_question_in_plain_text(make_request: MakeRequest) -> None:
    parts = [{"type": "text", "text": "Where is my order?"}]

    assert _question(make_request(messages=[{"role": "user", "content": parts}])) == _question(
        make_request(messages=[{"role": "user", "content": "Where is my order?"}])
    )


@pytest.mark.parametrize("role", ["system", "assistant"])
def test_request_not_ending_in_a_user_message_has_no_question(
    make_request: MakeRequest, role: str
) -> None:
    messages = [{"role": "user", "content": "Hi"}, {"role": role, "content": "Where is my order?"}]

    assert _question(make_request(messages=messages)) is None


def test_route_without_meaning_match_has_no_question(make_request: MakeRequest) -> None:
    policy = RoutePolicy(cache=CachePolicy(semantic=False))

    assert _question(make_request(), policy) is None
