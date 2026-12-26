"""`gateway_overhead_seconds` through the real chat endpoint: provider time never counts."""

import asyncio
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from prometheus_client import REGISTRY

from tomato_gateway import attempts

pytestmark = pytest.mark.integration

StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
PROVIDER_S = 0.3
# Generous: the local stand-in Redis is slow Python; the point is that 0.3 s per provider call
# never shows up here.
OVERHEAD_CEILING_S = 0.15
COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "gpt-4.1-mini",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi."}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11},
}
CHUNK = {
    "id": "c1",
    "object": "chat.completion.chunk",
    "choices": [{"index": 0, "delta": {"content": "Hi."}, "finish_reason": None}],
}
ANTHROPIC_MESSAGE = {
    "id": "msg_1",
    "model": "claude-haiku-5-5",
    "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "From Anthropic."}],
    "usage": {"input_tokens": 8, "output_tokens": 2},
}


def _sample(name: str, stream: str) -> float:
    return REGISTRY.get_sample_value(f"gateway_overhead_seconds_{name}", {"stream": stream}) or 0.0


async def _slow_openai(request: httpx.Request) -> httpx.Response:
    await asyncio.sleep(PROVIDER_S)
    if orjson.loads(request.content).get("stream"):
        body = b"data: " + orjson.dumps(CHUNK) + b"\n\ndata: [DONE]\n\n"
        return httpx.Response(200, content=body)
    return httpx.Response(200, json=COMPLETION)


async def _slow_failure(_: httpx.Request) -> httpx.Response:
    await asyncio.sleep(PROVIDER_S)
    return httpx.Response(503, json={"error": {"message": "upstream 503"}})


async def _timed(client: httpx.AsyncClient, key: str, **body: Any) -> tuple[httpx.Response, float]:
    started = time.perf_counter()
    response = await client.post(
        "/v1/chat/completions", json={**CHAT, **body}, headers={"Authorization": f"Bearer {key}"}
    )
    return response, time.perf_counter() - started


@respx.mock
@pytest.mark.parametrize("stream", [False, True], ids=["non-stream", "stream"])
async def test_a_slow_provider_does_not_count_as_overhead(
    start_gateway: StartGateway, issue_key: Callable[..., str], stream: bool
) -> None:
    respx.post(OPENAI_URL).mock(side_effect=_slow_openai)
    label = str(stream).lower()
    async with start_gateway() as client:
        count, total = _sample("count", label), _sample("sum", label)
        response, elapsed = await _timed(client, issue_key(), stream=stream)

    assert response.status_code == 200
    assert elapsed >= PROVIDER_S
    assert _sample("count", label) == count + 1
    assert _sample("sum", label) - total < OVERHEAD_CEILING_S


@respx.mock
async def test_failed_attempts_and_backoff_before_a_fallback_are_provider_time(
    start_gateway: StartGateway, issue_key: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The backoff is random in [0, cap]; pinned here so leaving it out of provider time would
    # show up as at least PROVIDER_S of overhead.
    monkeypatch.setattr(attempts, "full_jitter_backoff_s", lambda *_: PROVIDER_S)
    respx.post(OPENAI_URL).mock(side_effect=_slow_failure)
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(200, json=ANTHROPIC_MESSAGE))
    async with start_gateway(retry_backoff_cap_s=1.0) as client:
        total = _sample("sum", "false")
        response, elapsed = await _timed(client, issue_key())

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "From Anthropic."
    assert elapsed >= 3 * PROVIDER_S  # two slow failures and one backoff
    assert _sample("sum", "false") - total < OVERHEAD_CEILING_S


@respx.mock
async def test_a_request_every_provider_fails_is_not_measured(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(503, json={"error": {}}))
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(503, json={"error": {}}))
    async with start_gateway(retry_backoff_base_s=0.001, retry_backoff_cap_s=0.002) as client:
        count = _sample("count", "false")
        response, _ = await _timed(client, issue_key())

    assert response.status_code >= 500
    assert _sample("count", "false") == count
