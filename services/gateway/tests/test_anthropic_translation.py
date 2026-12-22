import json
from collections.abc import Callable
from typing import Any

import pytest
from openai.types.chat import (
    ChatCompletion,
    ChatCompletionChunk,
    ChatCompletionMessageFunctionToolCall,
)

from tomato_common.projection import DeploymentConfig
from tomato_gateway.errors import InvalidRequestError
from tomato_gateway.providers.anthropic import (
    AnthropicStreamTranslator,
    build_messages_request,
    convert_tool_choice,
    to_openai_completion,
)
from tomato_gateway.schemas import ChatCompletionRequest

DeploymentFactory = Callable[..., DeploymentConfig]
RequestFactory = Callable[..., ChatCompletionRequest]

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_order",
        "description": "Look up an order",
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}}},
    },
}


def test_system_and_developer_messages_become_top_level_system(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(
        messages=[
            {"role": "system", "content": "Be brief."},
            {"role": "developer", "content": "Amounts are in INR."},
            {"role": "user", "content": "Hi"},
        ]
    )

    body = build_messages_request(request, make_deployment(), stream=False)

    assert body["system"] == "Be brief.\n\nAmounts are in INR."
    assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Hi"}]}]


def test_json_schema_output_is_requested_in_the_system_prompt(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    request = make_request(
        messages=[{"role": "system", "content": "Be brief."}, {"role": "user", "content": "Hi"}],
        response_format={"type": "json_schema", "json_schema": {"name": "r", "schema": schema}},
    )

    body = build_messages_request(request, make_deployment(), stream=False)

    assert body["system"] == (
        "Be brief.\n\nReply with only a JSON value that matches this JSON schema, with no other "
        'text:\n{"type":"object","properties":{"ok":{"type":"boolean"}}}'
    )
    assert "response_format" not in body


def test_json_object_output_is_requested_in_the_system_prompt(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(response_format={"type": "json_object"})

    body = build_messages_request(request, make_deployment(), stream=False)

    assert body["system"] == "Reply with only a JSON object, with no other text."


def test_text_response_format_adds_no_instruction(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    body = build_messages_request(
        make_request(response_format={"type": "text"}), make_deployment(), stream=False
    )

    assert "system" not in body


def test_sampling_parameters_are_never_forwarded(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(temperature=0.2, top_p=0.9)

    body = build_messages_request(request, make_deployment(), stream=False)

    assert "temperature" not in body
    assert "top_p" not in body


@pytest.mark.parametrize(
    ("requested", "expected"),
    [({}, 4_096), ({"max_tokens": 100}, 100), ({"max_completion_tokens": 99_999}, 4_096)],
)
def test_max_tokens_defaults_to_and_is_capped_by_deployment_limit(
    make_request: RequestFactory,
    make_deployment: DeploymentFactory,
    requested: dict[str, int],
    expected: int,
) -> None:
    body = build_messages_request(make_request(**requested), make_deployment(), stream=False)

    assert body["max_tokens"] == expected


def test_tool_call_round_trip_merges_parallel_tool_results_into_one_user_turn(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(
        tools=[WEATHER_TOOL],
        messages=[
            {"role": "user", "content": "Check orders 1 and 2"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "get_order", "arguments": '{"order_id": "1"}'},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "get_order", "arguments": '{"order_id": "2"}'},
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "delivered"},
            {"role": "tool", "tool_call_id": "call_2", "content": "late"},
        ],
    )

    body = build_messages_request(request, make_deployment(), stream=False)

    assert [message["role"] for message in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][1]["content"] == [
        {"type": "tool_use", "id": "call_1", "name": "get_order", "input": {"order_id": "1"}},
        {"type": "tool_use", "id": "call_2", "name": "get_order", "input": {"order_id": "2"}},
    ]
    assert body["messages"][2]["content"] == [
        {"type": "tool_result", "tool_use_id": "call_1", "content": "delivered"},
        {"type": "tool_result", "tool_use_id": "call_2", "content": "late"},
    ]
    assert body["tools"] == [
        {
            "name": "get_order",
            "input_schema": WEATHER_TOOL["function"]["parameters"],  # type: ignore[index]
            "description": "Look up an order",
        }
    ]


def test_invalid_tool_call_arguments_are_rejected(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(
        messages=[
            {
                "role": "assistant",
                "tool_calls": [
                    {"id": "c1", "function": {"name": "get_order", "arguments": "{not json"}}
                ],
            }
        ]
    )

    with pytest.raises(InvalidRequestError, match="valid JSON"):
        build_messages_request(request, make_deployment(), stream=False)


def test_tool_message_without_tool_call_id_is_rejected(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(messages=[{"role": "tool", "content": "done"}])

    with pytest.raises(InvalidRequestError, match="tool_call_id"):
        build_messages_request(request, make_deployment(), stream=False)


def test_images_translate_from_data_urls_and_web_urls(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Is this food damaged?"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0K"}},
                    {"type": "image_url", "image_url": {"url": "https://cdn.test/a.jpg"}},
                ],
            }
        ]
    )

    content = build_messages_request(request, make_deployment(), stream=False)["messages"][0][
        "content"
    ]

    assert content[1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0K"},
    }
    assert content[2] == {
        "type": "image",
        "source": {"type": "url", "url": "https://cdn.test/a.jpg"},
    }


def test_unsupported_content_part_is_rejected(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    request = make_request(
        messages=[{"role": "user", "content": [{"type": "input_audio", "input_audio": {}}]}]
    )

    with pytest.raises(InvalidRequestError, match="input_audio"):
        build_messages_request(request, make_deployment(), stream=False)


def test_deployment_request_overrides_are_applied(
    make_request: RequestFactory, make_deployment: DeploymentFactory
) -> None:
    deployment = make_deployment(request_overrides={"thinking": {"type": "disabled"}})

    body = build_messages_request(make_request(), deployment, stream=True)

    assert body["thinking"] == {"type": "disabled"}
    assert body["stream"] is True


@pytest.mark.parametrize(
    ("tool_choice", "parallel", "supports_forced", "expected"),
    [
        (None, None, True, None),
        ("auto", None, True, {"type": "auto"}),
        ("none", False, True, {"type": "none"}),
        ("required", None, True, {"type": "any"}),
        ("required", None, False, {"type": "auto"}),
        (
            {"type": "function", "function": {"name": "get_order"}},
            None,
            True,
            {"type": "tool", "name": "get_order"},
        ),
        ({"type": "function", "function": {"name": "get_order"}}, None, False, {"type": "auto"}),
        (None, False, True, {"type": "auto", "disable_parallel_tool_use": True}),
        ("required", False, True, {"type": "any", "disable_parallel_tool_use": True}),
    ],
)
def test_tool_choice_mapping(
    tool_choice: Any, parallel: bool | None, supports_forced: bool, expected: Any
) -> None:
    converted = convert_tool_choice(
        tool_choice, parallel_tool_calls=parallel, supports_forced=supports_forced
    )

    assert converted == expected


def test_unknown_tool_choice_is_rejected() -> None:
    with pytest.raises(InvalidRequestError):
        convert_tool_choice("sometimes", parallel_tool_calls=None, supports_forced=True)


def test_completion_translates_text_tool_calls_and_cached_usage() -> None:
    message = {
        "id": "msg_1",
        "model": "claude-haiku-5-5",
        "stop_reason": "tool_use",
        "content": [
            {"type": "thinking", "thinking": ""},
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "toolu_1", "name": "get_order", "input": {"id": "4521"}},
        ],
        "usage": {
            "input_tokens": 10,
            "cache_read_input_tokens": 30,
            "cache_creation_input_tokens": 5,
            "output_tokens": 7,
        },
    }

    completion = to_openai_completion(message, created=1_700_000_000)

    choice = completion.body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Checking."
    assert choice["message"]["tool_calls"] == [
        {
            "id": "toolu_1",
            "type": "function",
            "function": {"name": "get_order", "arguments": '{"id":"4521"}'},
        }
    ]
    assert completion.usage.prompt_tokens == 45
    assert completion.usage.cached_tokens == 30
    assert completion.usage.completion_tokens == 7
    assert completion.body["usage"]["total_tokens"] == 52


def test_completion_with_only_tool_calls_has_null_content() -> None:
    message = {
        "id": "msg_2",
        "model": "m",
        "stop_reason": "tool_use",
        "content": [{"type": "tool_use", "id": "t", "name": "f", "input": {}}],
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }

    completion = to_openai_completion(message, created=0)

    assert completion.body["choices"][0]["message"]["content"] is None


def _feed_all(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    translator = AnthropicStreamTranslator(created=1)
    return [chunk for event in events for chunk in translator.feed(event)]


def test_stream_with_text_and_tool_call_produces_openai_chunks_and_final_usage() -> None:
    chunks = _feed_all(
        [
            {
                "type": "message_start",
                "message": {
                    "id": "msg_9",
                    "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 10, "cache_read_input_tokens": 5},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "Hi"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {
                    "type": "tool_use",
                    "id": "toolu_1",
                    "name": "get_order",
                    "input": {},
                },
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"order_'},
            },
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": 'id": "4521"}'},
            },
            {"type": "content_block_stop", "index": 1},
            {"type": "ping"},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "tool_use"},
                "usage": {"output_tokens": 20},
            },
            {"type": "message_stop"},
        ]
    )

    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    assert chunks[1]["choices"][0]["delta"] == {"content": "Hi"}
    tool_deltas = [
        call
        for chunk in chunks
        if chunk["choices"]
        for call in chunk["choices"][0]["delta"].get("tool_calls", [])
    ]
    assert tool_deltas[0] == {
        "index": 0,
        "id": "toolu_1",
        "type": "function",
        "function": {"name": "get_order", "arguments": ""},
    }
    assert "".join(call["function"]["arguments"] for call in tool_deltas) == '{"order_id": "4521"}'
    assert chunks[-2]["choices"][0]["finish_reason"] == "tool_calls"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"] == {
        "prompt_tokens": 15,
        "completion_tokens": 20,
        "total_tokens": 35,
        "prompt_tokens_details": {"cached_tokens": 5},
    }
    assert {chunk["id"] for chunk in chunks} == {"msg_9"}
    assert {chunk["object"] for chunk in chunks} == {"chat.completion.chunk"}


def test_second_tool_call_in_stream_gets_next_openai_index() -> None:
    chunks = _feed_all(
        [
            {"type": "message_start", "message": {"id": "m", "model": "x", "usage": {}}},
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "a", "name": "f", "input": {}},
            },
            {
                "type": "content_block_start",
                "index": 2,
                "content_block": {"type": "tool_use", "id": "b", "name": "f", "input": {}},
            },
            {
                "type": "content_block_delta",
                "index": 2,
                "delta": {"type": "input_json_delta", "partial_json": "{}"},
            },
        ]
    )

    indexes = [chunk["choices"][0]["delta"]["tool_calls"][0]["index"] for chunk in chunks[1:]]
    assert indexes == [0, 1, 1]


def _stream_events_for(message: dict[str, Any], fragment_size: int) -> list[dict[str, Any]]:
    """Replay a finished Anthropic message as the stream events Anthropic would send for it,
    with tool input cut into `fragment_size`-character input_json_delta pieces."""
    events: list[dict[str, Any]] = [
        {"type": "message_start", "message": {"id": message["id"], "model": message["model"]}}
    ]
    for index, block in enumerate(message["content"]):
        if block["type"] == "text":
            start = {"type": "text", "text": ""}
            deltas = [{"type": "text_delta", "text": block["text"]}]
        else:
            start = {**block, "input": {}}
            arguments = json.dumps(block["input"], ensure_ascii=False)
            deltas = [
                {"type": "input_json_delta", "partial_json": arguments[i : i + fragment_size]}
                for i in range(0, len(arguments), fragment_size)
            ]
        events.append({"type": "content_block_start", "index": index, "content_block": start})
        events += [{"type": "content_block_delta", "index": index, "delta": d} for d in deltas]
        events.append({"type": "content_block_stop", "index": index})
    events.append(
        {
            "type": "message_delta",
            "delta": {"stop_reason": message["stop_reason"]},
            "usage": message["usage"],
        }
    )
    events.append({"type": "message_stop"})
    return events


def _assemble_tool_calls(chunks: list[dict[str, Any]]) -> list[tuple[str, str, Any]]:
    """Accumulate streamed tool calls by index, the way OpenAI SDK clients do."""
    calls: dict[int, dict[str, str]] = {}
    for raw in chunks:
        chunk = ChatCompletionChunk.model_validate(raw)
        for choice in chunk.choices:
            for delta in choice.delta.tool_calls or []:
                call = calls.setdefault(delta.index, {"id": "", "name": "", "arguments": ""})
                call["id"] += delta.id or ""
                if delta.function:
                    call["name"] += delta.function.name or ""
                    call["arguments"] += delta.function.arguments or ""
    return [
        (call["id"], call["name"], json.loads(call["arguments"]))
        for _, call in sorted(calls.items())
    ]


PARALLEL_TOOLS_MESSAGE = {
    "id": "msg_p",
    "model": "claude-haiku-5-5",
    "stop_reason": "tool_use",
    "content": [
        {"type": "text", "text": "Checking both orders."},
        {
            "type": "tool_use",
            "id": "toolu_a",
            "name": "get_order",
            "input": {"order_id": "4521", "note": "नई दिल्ली 🚚", "items": [1, 2]},
        },
        {"type": "tool_use", "id": "toolu_b", "name": "get_refund", "input": {"order_id": "9"}},
    ],
    "usage": {"input_tokens": 20, "output_tokens": 30},
}


@pytest.mark.parametrize("fragment_size", [1, 3, 7, 1000])
def test_streamed_tool_calls_equal_the_non_streamed_tool_calls(fragment_size: int) -> None:
    streamed = _assemble_tool_calls(
        _feed_all(_stream_events_for(PARALLEL_TOOLS_MESSAGE, fragment_size))
    )

    completion = ChatCompletion.model_validate(
        to_openai_completion(PARALLEL_TOOLS_MESSAGE, created=1).body
    )
    tool_calls = completion.choices[0].message.tool_calls or []
    non_streamed = [
        (call.id, call.function.name, json.loads(call.function.arguments))
        for call in tool_calls
        if isinstance(call, ChatCompletionMessageFunctionToolCall)
    ]
    assert len(non_streamed) == 2
    assert streamed == non_streamed


def test_parallel_tool_calls_keep_their_order_and_openai_indexes() -> None:
    chunks = _feed_all(_stream_events_for(PARALLEL_TOOLS_MESSAGE, fragment_size=4))

    tool_deltas = [
        call
        for chunk in chunks
        if chunk["choices"]
        for call in chunk["choices"][0]["delta"].get("tool_calls", [])
    ]
    starts = [(call["index"], call["id"]) for call in tool_deltas if "id" in call]
    assert starts == [(0, "toolu_a"), (1, "toolu_b")]
    indexes = [call["index"] for call in tool_deltas]
    assert indexes == sorted(indexes)
    final = ChatCompletionChunk.model_validate(chunks[-2])
    assert final.choices[0].finish_reason == "tool_calls"
