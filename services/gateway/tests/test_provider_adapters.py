from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import orjson
import pytest
import respx

from tomato_common.projection import DeploymentConfig, ProviderConfig
from tomato_gateway.providers.anthropic import ANTHROPIC_VERSION, AnthropicAdapter
from tomato_gateway.providers.base import ErrorClass, ProviderError, classify_status
from tomato_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from tomato_gateway.schemas import ChatCompletionRequest

DeploymentFactory = Callable[..., DeploymentConfig]
RequestFactory = Callable[..., ChatCompletionRequest]

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"


def _sse(*payloads: dict[str, Any] | str) -> bytes:
    lines = []
    for payload in payloads:
        data = payload if isinstance(payload, str) else orjson.dumps(payload).decode()
        lines.append(f"data: {data}\n\n")
    return "".join(lines).encode()


async def _collect(chunks: AsyncIterator[dict[str, Any]]) -> list[dict[str, Any]]:
    return [chunk async for chunk in chunks]


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as http_client:
        yield http_client


@pytest.fixture
def openai_adapter(
    openai_provider: ProviderConfig, client: httpx.AsyncClient
) -> OpenAICompatibleAdapter:
    return OpenAICompatibleAdapter(openai_provider, "sk-test", client)


@pytest.fixture
def anthropic_adapter(
    anthropic_provider: ProviderConfig, client: httpx.AsyncClient
) -> AnthropicAdapter:
    return AnthropicAdapter(anthropic_provider, "sk-ant-test", client)


@pytest.fixture
def openai_deployment(make_deployment: DeploymentFactory) -> DeploymentConfig:
    return make_deployment(id="openai/gpt-4.1-mini", provider="openai", model_id="gpt-4.1-mini")


@respx.mock
async def test_openai_request_uses_deployment_model_and_strips_gateway_fields(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    route = respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "Hi"}}],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 3,
                    "prompt_tokens_details": {"cached_tokens": 4},
                },
            },
        )
    )

    completion = await openai_adapter.complete(
        make_request(model="auto", temperature=0.3, tomato_variables={"x": 1}), openai_deployment
    )

    sent = orjson.loads(route.calls.last.request.content)
    assert sent["model"] == "gpt-4.1-mini"
    assert sent["temperature"] == 0.3
    assert "tomato_variables" not in sent
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-test"
    assert completion.body["id"] == "chatcmpl-1"
    assert (completion.usage.prompt_tokens, completion.usage.cached_tokens) == (12, 4)


@respx.mock
async def test_openai_stream_always_requests_usage_and_yields_chunks(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    content_chunk = {"id": "c", "choices": [{"index": 0, "delta": {"content": "Hi"}}]}
    usage_chunk = {"id": "c", "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
    route = respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(200, content=_sse(content_chunk, usage_chunk, "[DONE]"))
    )

    chunks = await _collect(openai_adapter.stream(make_request(stream=True), openai_deployment))

    sent = orjson.loads(route.calls.last.request.content)
    assert sent["stream"] is True
    assert sent["stream_options"] == {"include_usage": True}
    assert chunks == [content_chunk, usage_chunk]


@pytest.mark.parametrize(
    ("status_code", "expected_class"),
    [
        (429, ErrorClass.RATE_LIMITED),
        (500, ErrorClass.RETRYABLE),
        (503, ErrorClass.RETRYABLE),
        (529, ErrorClass.RETRYABLE),
        (400, ErrorClass.FATAL_CLIENT),
        (413, ErrorClass.FATAL_CLIENT),
        (401, ErrorClass.FATAL_PROVIDER),
        (403, ErrorClass.FATAL_PROVIDER),
    ],
)
@respx.mock
async def test_http_errors_are_classified(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
    status_code: int,
    expected_class: ErrorClass,
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(status_code, json={"error": "x"}))

    with pytest.raises(ProviderError) as raised:
        await openai_adapter.complete(make_request(), openai_deployment)

    assert raised.value.error_class is expected_class
    assert raised.value.status_code == status_code


@respx.mock
async def test_rate_limit_carries_retry_after(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(429, headers={"Retry-After": "7"}))

    with pytest.raises(ProviderError) as raised:
        await openai_adapter.complete(make_request(), openai_deployment)

    assert raised.value.retry_after_s == 7.0


@respx.mock
async def test_connect_timeout_is_retryable(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    respx.post(OPENAI_URL).mock(side_effect=httpx.ConnectTimeout("slow"))

    with pytest.raises(ProviderError) as raised:
        await openai_adapter.complete(make_request(), openai_deployment)

    assert raised.value.error_class is ErrorClass.RETRYABLE


@respx.mock
async def test_stream_error_status_raises_before_any_chunk(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(503, text="overloaded"))

    with pytest.raises(ProviderError) as raised:
        await anext(openai_adapter.stream(make_request(stream=True), openai_deployment))

    assert raised.value.error_class is ErrorClass.RETRYABLE


@respx.mock
async def test_anthropic_request_headers_and_translated_stream(
    anthropic_adapter: AnthropicAdapter,
    make_deployment: DeploymentFactory,
    make_request: RequestFactory,
) -> None:
    body = (
        b"event: message_start\n"
        b'data: {"type":"message_start","message":{"id":"msg_1","model":"claude-haiku-5-5",'
        b'"usage":{"input_tokens":9}}}\n\n'
        b"event: content_block_delta\n"
        b'data: {"type":"content_block_delta","index":0,'
        b'"delta":{"type":"text_delta","text":"Hello"}}\n\n'
        b"event: message_delta\n"
        b'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},'
        b'"usage":{"output_tokens":2}}\n\n'
        b"event: message_stop\n"
        b'data: {"type":"message_stop"}\n\n'
    )
    route = respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(200, content=body))

    chunks = await _collect(anthropic_adapter.stream(make_request(stream=True), make_deployment()))

    headers = route.calls.last.request.headers
    assert headers["x-api-key"] == "sk-ant-test"
    assert headers["anthropic-version"] == ANTHROPIC_VERSION
    assert [chunk["choices"][0]["delta"] for chunk in chunks[:2]] == [
        {"role": "assistant", "content": ""},
        {"content": "Hello"},
    ]
    assert chunks[2]["choices"][0]["finish_reason"] == "stop"
    assert chunks[3]["usage"]["total_tokens"] == 11


@respx.mock
async def test_anthropic_overloaded_stream_event_raises_retryable_error(
    anthropic_adapter: AnthropicAdapter,
    make_deployment: DeploymentFactory,
    make_request: RequestFactory,
) -> None:
    body = _sse({"type": "error", "error": {"type": "overloaded_error", "message": "busy"}})
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(200, content=body))

    with pytest.raises(ProviderError) as raised:
        await _collect(anthropic_adapter.stream(make_request(stream=True), make_deployment()))

    assert raised.value.error_class is ErrorClass.RETRYABLE
    assert "busy" in raised.value.message


HINDI_AND_EMOJI = "नमस्ते दुनिया 👋🏽 🇮🇳"


async def _in_pieces(body: bytes, size: int) -> AsyncIterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


@respx.mock
async def test_openai_stream_rebuilds_characters_split_across_network_reads(
    openai_adapter: OpenAICompatibleAdapter,
    openai_deployment: DeploymentConfig,
    make_request: RequestFactory,
) -> None:
    chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "gpt-4.1-mini",
        "choices": [{"index": 0, "delta": {"content": HINDI_AND_EMOJI}, "finish_reason": None}],
    }
    # 2-byte reads split every 3-byte Devanagari and 4-byte emoji character.
    respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(200, content=_in_pieces(_sse(chunk, "[DONE]"), 2))
    )

    chunks = await _collect(openai_adapter.stream(make_request(stream=True), openai_deployment))

    assert [c["choices"][0]["delta"]["content"] for c in chunks] == [HINDI_AND_EMOJI]


@respx.mock
async def test_anthropic_stream_rebuilds_characters_split_across_network_reads(
    anthropic_adapter: AnthropicAdapter,
    make_deployment: DeploymentFactory,
    make_request: RequestFactory,
) -> None:
    delta = {"type": "text_delta", "text": HINDI_AND_EMOJI}
    body = (
        b'event: message_start\ndata: {"type":"message_start","message":{"id":"m","model":"x",'
        b'"usage":{"input_tokens":1}}}\n\n'
        b"event: content_block_delta\ndata: "
        + orjson.dumps({"type": "content_block_delta", "index": 0, "delta": delta})
        + b'\n\nevent: message_stop\ndata: {"type":"message_stop"}\n\n'
    )
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(200, content=_in_pieces(body, 2)))

    chunks = await _collect(anthropic_adapter.stream(make_request(stream=True), make_deployment()))

    assert chunks[1]["choices"][0]["delta"] == {"content": HINDI_AND_EMOJI}


SIGNED = {"google": {"thought_signature": "sig-1"}}
UNSIGNED = {"google": {"thought_signature": "skip_thought_signature_validator"}}


def _tool_call(number: int, **extra: Any) -> dict[str, Any]:
    function = {"name": "get_order", "arguments": "{}"}
    return {"id": f"call-{number}", "type": "function", "function": function, **extra}


@pytest.mark.parametrize(
    ("model_id", "expected"),
    [
        # Its own signature is returned; the first call of a step without one is marked.
        ("gemini-3.5-flash-lite", [SIGNED, UNSIGNED, None]),
        ("gpt-4.1-mini", [None, None, None]),
    ],
)
@respx.mock
async def test_tool_call_signatures_reach_gemini_only(
    openai_adapter: OpenAICompatibleAdapter,
    make_deployment: DeploymentFactory,
    make_request: RequestFactory,
    model_id: str,
    expected: list[dict[str, Any] | None],
) -> None:
    route = respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, json={"choices": []}))
    messages = [
        {"role": "user", "content": "Where are my orders?"},
        {"role": "assistant", "tool_calls": [_tool_call(1, extra_content=SIGNED)]},
        {"role": "tool", "tool_call_id": "call-1", "content": "{}"},
        {"role": "assistant", "tool_calls": [_tool_call(2), _tool_call(3)]},
        {"role": "tool", "tool_call_id": "call-2", "content": "{}"},
        {"role": "tool", "tool_call_id": "call-3", "content": "{}"},
    ]

    await openai_adapter.complete(
        make_request(messages=messages), make_deployment(model_id=model_id, provider="openai")
    )

    sent = orjson.loads(route.calls.last.request.content)["messages"]
    calls = [call for message in sent for call in message.get("tool_calls", [])]
    assert [call.get("extra_content") for call in calls] == expected


@pytest.mark.parametrize(
    ("status", "message", "expected"),
    [
        (400, "Your credit balance is too low to access the API.", ErrorClass.FATAL_PROVIDER),
        (400, "API key not valid. Please pass a valid API key.", ErrorClass.FATAL_PROVIDER),
        (402, "Insufficient credits", ErrorClass.FATAL_PROVIDER),
        (404, "This model is no longer available.", ErrorClass.MODEL_UNAVAILABLE),
        (400, "messages: field required", ErrorClass.FATAL_CLIENT),
        (422, "bad value", ErrorClass.FATAL_CLIENT),
    ],
)
def test_only_the_callers_own_mistakes_are_client_errors(
    status: int, message: str, expected: ErrorClass
) -> None:
    assert classify_status(status, message) is expected
