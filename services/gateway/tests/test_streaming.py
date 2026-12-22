"""Stream relay and client-disconnect behaviour: a client that leaves must stop provider work."""

import asyncio
from collections.abc import AsyncGenerator
from typing import Any

import pytest
from openai.types.chat import ChatCompletionChunk
from starlette.requests import ClientDisconnect, Request
from starlette.types import Message, Scope
from structlog.testing import capture_logs

from tomato_common.money import TokenPrices
from tomato_common.projection import DeploymentConfig
from tomato_gateway.accounting import UsageMeter
from tomato_gateway.errors import ClientDisconnectedError
from tomato_gateway.providers.base import ErrorClass, ProviderError
from tomato_gateway.schemas import PROVIDER_USAGE_FIELD, ChatCompletionRequest, TokenUsage
from tomato_gateway.sse import DONE_EVENT, with_heartbeat
from tomato_gateway.streaming import (
    ProviderStreamResponse,
    first_chunk,
    relay_events,
    unless_client_leaves,
)

TIMEOUT_S = 2


def _chunk(
    content: str | None = None,
    *,
    finish: str | None = None,
    usage: dict[str, int] | None = None,
) -> dict[str, Any]:
    chunk: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "m",
        "choices": [],
    }
    if usage is not None:
        chunk["usage"] = usage
    else:
        delta = {} if content is None else {"content": content}
        chunk["choices"] = [{"index": 0, "delta": delta, "finish_reason": finish}]
    return chunk


class EndlessProvider:
    """Stands in for a provider stream: produces chunks until it is closed."""

    def __init__(self, *, first_delay_s: float = 0, delay_s: float = 0.01) -> None:
        self.produced = 0
        self.closed = asyncio.Event()
        self._first_delay_s = first_delay_s
        self._delay_s = delay_s

    async def stream(self) -> AsyncGenerator[dict[str, Any]]:
        try:
            await asyncio.sleep(self._first_delay_s)
            while True:
                self.produced += 1
                yield _chunk(f"w{self.produced} ")
                await asyncio.sleep(self._delay_s)
        finally:
            self.closed.set()


def _ignore(_: ProviderError) -> None:
    return None


def _meter() -> UsageMeter:
    deployment = DeploymentConfig(
        id="openai/m",
        provider="openai",
        model_id="m",
        tier="small",
        context_window=1_000,
        max_output_tokens=100,
        supports_tools=True,
        supports_vision=True,
        supports_forced_tool_choice=True,
        prices=TokenPrices(input=1_000_000, output=2_000_000, cached_input=0),
        quality_score=0.5,
    )
    request = ChatCompletionRequest(
        model="auto", messages=[{"role": "user", "content": "12345678"}]
    )
    return UsageMeter(deployment, request)


async def _response_for(
    provider: EndlessProvider, on_close: Any = lambda: None
) -> ProviderStreamResponse:
    events = with_heartbeat(provider.stream(), interval_s=15)
    first = await first_chunk(events)
    assert first is not None
    body = relay_events(
        first, events, meter=_meter(), include_usage=False, on_provider_error=_ignore
    )
    return ProviderStreamResponse(body, {}, on_close=on_close)


def _scope(spec_version: str) -> Scope:
    return {"type": "http", "asgi": {"version": "3.0", "spec_version": spec_version}}


def _request(receive: Any) -> Request:
    return Request({"type": "http"}, receive)


async def _never_disconnects() -> Message:
    await asyncio.Event().wait()
    raise AssertionError("unreachable")


@pytest.mark.parametrize(
    "provider",
    [
        pytest.param(EndlessProvider(), id="paced-provider"),
        # A provider faster than the client fills the relay buffer, so the relay is blocked
        # on a full queue (not inside the provider) when the client leaves.
        pytest.param(EndlessProvider(delay_s=0), id="provider-faster-than-client"),
    ],
)
async def test_client_disconnect_mid_stream_closes_the_provider_stream(
    provider: EndlessProvider,
) -> None:
    response = await _response_for(provider)
    bodies: list[bytes] = []
    enough_sent = asyncio.Event()

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            bodies.append(message["body"])
            if len(bodies) == 3:
                enough_sent.set()
            await asyncio.sleep(0.005)

    async def receive() -> Message:
        await enough_sent.wait()
        return {"type": "http.disconnect"}

    await asyncio.wait_for(response(_scope("2.3"), receive, send), TIMEOUT_S)

    assert provider.closed.is_set()
    produced_at_close = provider.produced
    await asyncio.sleep(0.05)
    assert provider.produced == produced_at_close
    assert DONE_EVENT not in bodies


async def test_write_to_departed_client_closes_the_provider_stream() -> None:
    """ASGI 2.4 servers report a departed client by failing the write."""
    provider = EndlessProvider()
    response = await _response_for(provider)
    writes = 0

    async def send(message: Message) -> None:
        nonlocal writes
        if message["type"] == "http.response.body":
            writes += 1
            if writes == 3:
                raise OSError("connection reset by peer")

    with pytest.raises(ClientDisconnect):
        await asyncio.wait_for(response(_scope("2.4"), _never_disconnects, send), TIMEOUT_S)

    assert provider.closed.is_set()


async def test_stream_close_hook_runs_once_even_if_the_client_left_before_any_byte() -> None:
    provider = EndlessProvider()
    closed: list[bool] = []
    response = await _response_for(provider, on_close=lambda: closed.append(True))

    async def send(_: Message) -> None:
        raise OSError("connection reset by peer")

    with pytest.raises((ClientDisconnect, OSError)):
        await asyncio.wait_for(response(_scope("2.4"), _never_disconnects, send), TIMEOUT_S)

    assert closed == [True]


async def test_client_leaving_before_first_chunk_closes_the_provider_stream() -> None:
    provider = EndlessProvider(first_delay_s=10)
    events = with_heartbeat(provider.stream(), interval_s=15)

    async def receive() -> Message:
        await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    with capture_logs() as logs, pytest.raises(ClientDisconnectedError):
        await asyncio.wait_for(unless_client_leaves(_request(receive), first_chunk(events)), 1)

    assert provider.closed.is_set()
    assert provider.produced == 0
    assert {"event": "client_disconnected", "phase": "waiting_for_provider"} in [
        {key: log[key] for key in ("event", "phase") if key in log} for log in logs
    ]


async def test_client_leaving_cancels_a_non_streaming_provider_call() -> None:
    cancelled = asyncio.Event()

    async def slow_completion() -> str:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return "answer"

    async def receive() -> Message:
        await asyncio.sleep(0.01)
        return {"type": "http.disconnect"}

    with pytest.raises(ClientDisconnectedError):
        await asyncio.wait_for(unless_client_leaves(_request(receive), slow_completion()), 1)

    assert cancelled.is_set()


async def test_answer_is_returned_and_disconnect_watch_stopped_when_provider_wins() -> None:
    watch_stopped = asyncio.Event()

    async def receive() -> Message:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            watch_stopped.set()
            raise
        return {"type": "http.disconnect"}

    async def completion() -> str:
        return "answer"

    assert await unless_client_leaves(_request(receive), completion()) == "answer"
    assert watch_stopped.is_set()


async def test_provider_error_while_waiting_reaches_the_caller() -> None:
    async def failing_completion() -> str:
        raise ProviderError("openai", ErrorClass.RETRYABLE, "upstream 500")

    with pytest.raises(ProviderError, match="upstream 500"):
        await unless_client_leaves(_request(_never_disconnects), failing_completion())


async def _relay(
    chunks: list[dict[str, Any]], meter: UsageMeter | None = None, *, include_usage: bool = False
) -> list[bytes]:
    async def provider() -> AsyncGenerator[dict[str, Any]]:
        for chunk in chunks[1:]:
            yield chunk

    events = with_heartbeat(provider(), interval_s=15)
    body = relay_events(
        chunks[0],
        events,
        meter=meter or _meter(),
        include_usage=include_usage,
        on_provider_error=_ignore,
    )
    return [frame async for frame in body]


async def test_every_event_is_one_complete_utf8_json_frame_and_done_comes_last() -> None:
    texts = ["नमस्ते", " दुनिया", " 👋🏽", " 🇮🇳 ok"]
    frames = await _relay([*(_chunk(text) for text in texts), _chunk(finish="stop")])

    assert frames[-1] == DONE_EVENT
    content = ""
    for frame in frames[:-1]:
        assert frame.startswith(b"data: ")
        assert frame.endswith(b"\n\n")
        assert frame.count(b"\n\n") == 1
        chunk = ChatCompletionChunk.model_validate_json(frame.decode("utf-8")[len("data: ") :])
        content += chunk.choices[0].delta.content or ""
    assert content == "".join(texts)


async def test_usage_is_recorded_even_when_the_client_did_not_ask_for_it() -> None:
    usage = {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
    meter = _meter()

    frames = await _relay([_chunk("hi"), _chunk(finish="stop"), _chunk(usage=usage)], meter)

    assert not any(b'"usage"' in frame for frame in frames)
    metered = meter.result()
    assert (metered.usage.prompt_tokens, metered.usage.completion_tokens) == (5, 3)
    assert not metered.is_estimated


async def test_client_receives_provider_usage_unchanged_when_it_asked_for_it() -> None:
    usage = {
        "prompt_tokens": 5,
        "completion_tokens": 3,
        "total_tokens": 8,
        "prompt_tokens_details": {"cached_tokens": 2},
    }

    frames = await _relay([_chunk("hi"), _chunk(usage=usage)], include_usage=True)

    usage_frames = [frame for frame in frames if b'"usage"' in frame]
    assert len(usage_frames) == 1
    sent = ChatCompletionChunk.model_validate_json(usage_frames[0].decode()[len("data: ") :])
    assert sent.usage is not None
    assert sent.usage.model_dump(exclude_none=True) == usage


async def test_private_provider_usage_is_metered_and_never_sent_to_the_client() -> None:
    reported = TokenUsage(prompt_tokens=10, completion_tokens=4, cache_write_tokens=6)
    meter = _meter()

    frames = await _relay(
        [_chunk("hi"), {**_chunk(usage=reported.to_openai()), PROVIDER_USAGE_FIELD: reported}],
        meter,
        include_usage=True,
    )

    assert meter.result().usage == reported
    assert not any(PROVIDER_USAGE_FIELD.encode() in frame for frame in frames)


async def test_stream_without_final_usage_is_charged_from_the_relayed_text() -> None:
    meter = _meter()

    await _relay([_chunk("abcdefgh"), _chunk("ij")], meter)

    metered = meter.result()
    assert metered.is_estimated
    # 8-character prompt and 10 relayed characters, at ~4 characters per token.
    assert (metered.usage.prompt_tokens, metered.usage.completion_tokens) == (2, 3)
    assert metered.cost_micro_inr == 2 + 3 * 2


async def test_provider_failure_after_first_chunk_ends_with_error_event_then_done() -> None:
    async def provider() -> AsyncGenerator[dict[str, Any]]:
        yield _chunk("partial")
        raise ProviderError("openai", ErrorClass.RETRYABLE, "connection dropped")

    events = with_heartbeat(provider(), interval_s=15)
    first = await first_chunk(events)
    assert first is not None
    failures: list[ProviderError] = []
    body = relay_events(
        first, events, meter=_meter(), include_usage=False, on_provider_error=failures.append
    )
    frames = [frame async for frame in body]

    assert frames[-1] == DONE_EVENT
    assert b'"stream_interrupted"' in frames[-2]
    assert sum(b'"content":"partial"' in frame for frame in frames) == 1
    assert [failure.message for failure in failures] == ["connection dropped"]
