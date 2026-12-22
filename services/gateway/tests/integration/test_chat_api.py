import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import (
    CONFIG_CHANNEL,
    ConfigUpdate,
    TeamConfig,
    TeamConfigUpdate,
    revoked_api_key_key,
)

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
ANTHROPIC_URL = "https://anthropic.test/v1/messages"
CHAT = {"model": "auto", "messages": [{"role": "user", "content": "Where is order 4521?"}]}
OPENAI_COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "model": "gpt-4.1-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "On its way."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
}


def _auth(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _sse_body(*chunks: dict[str, Any]) -> bytes:
    events = [f"data: {orjson.dumps(chunk).decode()}\n\n" for chunk in chunks]
    return ("".join(events) + "data: [DONE]\n\n").encode()


def _events(response: httpx.Response) -> list[str]:
    return [line.removeprefix("data: ") for line in response.text.split("\n\n") if line]


async def test_missing_api_key_returns_openai_error_envelope(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/chat/completions", json=CHAT)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"
    assert response.json()["error"]["type"] == "authentication_error"


async def test_revoked_key_is_rejected_immediately(
    client: httpx.AsyncClient, redis: Redis, issue_key: Callable[..., str]
) -> None:
    await redis.set(revoked_api_key_key("team-1", "key-1"), "1")

    response = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key()))

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "api_key_revoked"


async def test_key_for_unknown_team_is_rejected(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    response = await client.post(
        "/v1/chat/completions", json=CHAT, headers=_auth(issue_key(team_id="ghost"))
    )

    assert response.status_code == 401


@respx.mock
async def test_auto_model_routes_to_cheapest_and_reports_routing_headers(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, json=OPENAI_COMPLETION))

    response = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key()))

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "On its way."
    assert response.headers["x-tomato-provider"] == "openai"
    assert response.headers["x-tomato-model"] == "gpt-4.1-mini"
    assert response.headers["x-tomato-trace-id"]


@respx.mock
async def test_known_model_name_routes_to_its_provider_in_openai_shape(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    respx.post(ANTHROPIC_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "msg_1",
                "model": "claude-haiku-5-5",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Delivered."}],
                "usage": {"input_tokens": 8, "output_tokens": 2},
            },
        )
    )

    response = await client.post(
        "/v1/chat/completions",
        json={**CHAT, "model": "claude-haiku-5-5"},
        headers=_auth(issue_key()),
    )

    body = response.json()
    assert response.headers["x-tomato-provider"] == "anthropic"
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "Delivered."}
    assert body["usage"]["total_tokens"] == 10


@respx.mock
async def test_stream_forwards_chunks_and_hides_usage_unless_requested(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    content_chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": None}],
    }
    usage_chunk = {
        "id": "c1",
        "object": "chat.completion.chunk",
        "choices": [],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }
    respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(200, content=_sse_body(content_chunk, usage_chunk))
    )

    response = await client.post(
        "/v1/chat/completions", json={**CHAT, "stream": True}, headers=_auth(issue_key())
    )

    events = _events(response)
    assert response.headers["content-type"].startswith("text/event-stream")
    assert events[-1] == "[DONE]"
    assert [orjson.loads(event) for event in events[:-1]] == [content_chunk]


@respx.mock
async def test_stream_with_include_usage_forwards_usage_chunk(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    usage_chunk = {"id": "c1", "choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, content=_sse_body(usage_chunk)))

    response = await client.post(
        "/v1/chat/completions",
        json={**CHAT, "stream": True, "stream_options": {"include_usage": True}},
        headers=_auth(issue_key()),
    )

    assert orjson.loads(_events(response)[0])["usage"]["prompt_tokens"] == 5


@respx.mock
async def test_stream_failing_everywhere_before_first_chunk_is_a_plain_http_error(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(503, text="overloaded"))
    respx.post(ANTHROPIC_URL).mock(return_value=httpx.Response(503, text="overloaded"))

    response = await client.post(
        "/v1/chat/completions", json={**CHAT, "stream": True}, headers=_auth(issue_key())
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "all_providers_unavailable"
    assert response.headers["retry-after"] == "1"


@respx.mock
async def test_provider_rejecting_the_request_returns_400(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(400, json={"error": "bad"}))

    response = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(issue_key()))

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request"


@pytest.mark.parametrize(
    ("content", "expected_status"),
    [(b"{not json", 400), (b"[]", 400), (b'{"model": "auto"}', 400), (b"x" * 60_000, 413)],
)
async def test_malformed_requests_are_rejected(
    client: httpx.AsyncClient, issue_key: Callable[..., str], content: bytes, expected_status: int
) -> None:
    response = await client.post(
        "/v1/chat/completions",
        content=content,
        headers={**_auth(issue_key()), "Content-Type": "application/json"},
    )

    assert response.status_code == expected_status
    assert "error" in response.json()


async def test_models_endpoint_lists_models_and_aliases(
    client: httpx.AsyncClient, issue_key: Callable[..., str]
) -> None:
    response = await client.get("/v1/models", headers=_auth(issue_key()))

    model_ids = {model["id"] for model in response.json()["data"]}
    assert {"gpt-4.1-mini", "claude-haiku-5-5", "auto", "tomato-cheap", "tomato-best"} <= model_ids


@respx.mock
async def test_team_update_pushed_over_pubsub_applies_without_restart(
    client: httpx.AsyncClient, redis: Redis, issue_key: Callable[..., str]
) -> None:
    respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, json=OPENAI_COMPLETION))
    api_key = issue_key()
    first = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(api_key))
    assert first.status_code == 200

    disabled = TeamConfig(version=2, team_id="team-1", org_id="org-1", is_active=False)
    update = ConfigUpdate(update=TeamConfigUpdate(config=disabled)).model_dump_json()

    for _ in range(50):
        # Re-published each round: the gateway subscribes in the background at startup and
        # pub/sub does not replay messages sent before the subscription existed.
        await redis.publish(CONFIG_CHANNEL, update)
        response = await client.post("/v1/chat/completions", json=CHAT, headers=_auth(api_key))
        if response.status_code == 401:
            break
        await asyncio.sleep(0.05)
    assert response.status_code == 401


async def test_readiness_reports_ready_when_redis_and_catalog_are_present(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/readyz")

    assert response.status_code == 200
