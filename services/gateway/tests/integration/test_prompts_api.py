"""Registered prompts through the chat endpoint (M6a): a request names a prompt, its variables
are checked and rendered, and a promoted version is served without a deploy."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from redis.asyncio import Redis

from tomato_common.projection import (
    ConfigUpdate,
    GuardrailPolicy,
    PiiMode,
    PromptConfig,
    PromptVersionConfig,
    RoutePolicy,
    TeamConfig,
    TeamConfigUpdate,
    team_config_key,
)
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, TraceEvent

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]
# The local stand-in Redis is slow to accept connections; the production trace timeout would
# drop traces these tests read.
SLOW_REDIS = {"trace_emit_timeout_s": 2.0}

VARIABLES_SCHEMA = {
    "type": "object",
    "properties": {"brand": {"type": "string"}, "order_id": {"type": "integer"}},
    "required": ["brand", "order_id"],
    "additionalProperties": False,
}


def _version(system: str, temperature: float | None = None) -> PromptVersionConfig:
    return PromptVersionConfig.model_validate(
        {
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": "Where is order {{order_id}}?"},
            ],
            "variables_schema": VARIABLES_SCHEMA,
            "temperature": temperature,
        }
    )


SUPPORT = PromptConfig(
    versions={
        1: _version("You help {{brand}} customers.", temperature=0.3),
        2: _version("You help {{brand}} customers. Be brief."),
    },
    labels={"production": 1, "canary": 2},
)


def _team(production: int = 1, **route_fields: Any) -> TeamConfig:
    prompt = SUPPORT.model_copy(update={"labels": {"production": production, "canary": 2}})
    return TeamConfig(
        version=production,
        team_id="team-1",
        org_id="org-1",
        is_active=True,
        routes={"default": RoutePolicy(**route_fields)},
        prompts={"support": prompt},
    )


def _completion(text: str = "On the way.") -> dict[str, Any]:
    return {
        "id": "chatcmpl-provider",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4.1-mini",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
        "usage": USAGE,
    }


def _mock_openai() -> respx.Route:
    return respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(200, content=orjson.dumps(_completion()))
    )


def _sent(route: respx.Route, call: int = 0) -> dict[str, Any]:
    return orjson.loads(route.calls[call].request.content)  # type: ignore[no-any-return]


def _headers(issue_key: Callable[..., str], **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key()}", **extra}


def _body(variables: Any = None, messages: list[dict[str, str]] | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"model": "auto", "messages": messages or []}
    if variables is not None:
        body["tomato_variables"] = variables
    return body


async def _traces(redis: Redis, expected: int = 1) -> list[TraceEvent]:
    for _ in range(200):
        if await redis.xlen(TRACE_STREAM) >= expected:
            break
        await asyncio.sleep(0.01)
    entries = await redis.xrange(TRACE_STREAM)
    events = [TraceEvent.decode(fields[TRACE_FIELD.encode()]) for _, fields in entries]
    return sorted(events, key=lambda event: event.ts)


GOOD = {"brand": "Tomato", "order_id": 4521}


@respx.mock
async def test_prompt_is_rendered_in_front_of_the_callers_messages(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_body(GOOD, [{"role": "user", "content": "Please hurry."}]),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": "support"}),
        )

    assert response.status_code == 200, response.text
    sent = _sent(provider)
    assert sent["messages"] == [
        {"role": "system", "content": "You help Tomato customers."},
        {"role": "user", "content": "Where is order 4521?"},
        {"role": "user", "content": "Please hurry."},
    ]
    assert sent["temperature"] == 0.3
    assert "tomato_variables" not in sent
    trace = (await _traces(redis))[0]
    assert (trace.prompt_name, trace.prompt_version, trace.prompt_label) == (
        "support",
        1,
        "production",
    )


@respx.mock
@pytest.mark.parametrize(
    ("reference", "version", "label"),
    [
        ("support@v2", 2, ""),
        ("support@canary", 2, "canary"),
        ("support@production", 1, "production"),
    ],
)
async def test_versions_and_labels_resolve(
    start_gateway: StartGateway,
    issue_key: Callable[..., str],
    redis: Redis,
    reference: str,
    version: int,
    label: str,
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_body(GOOD),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": reference}),
        )

    assert response.status_code == 200, response.text
    brief = _sent(provider)["messages"][0]["content"].endswith("Be brief.")
    assert brief is (version == 2)
    trace = (await _traces(redis))[0]
    assert (trace.prompt_version, trace.prompt_label) == (version, label)


@respx.mock
async def test_callers_temperature_wins_over_the_prompts(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        await http.post(
            "/v1/chat/completions",
            json={**_body(GOOD), "temperature": 1.1},
            headers=_headers(issue_key, **{"X-Tomato-Prompt": "support"}),
        )

    assert _sent(provider)["temperature"] == 1.1


@respx.mock
@pytest.mark.parametrize(
    ("reference", "message"),
    [
        ("nope", "no prompt 'nope'"),
        ("support@v9", "no version 9"),
        ("support@staging", "no label 'staging'"),
        ("Support!", "must be 'name'"),
    ],
)
async def test_unknown_prompts_are_refused_before_any_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str], reference: str, message: str
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_body(GOOD),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": reference}),
        )

    error = response.json()["error"]
    assert response.status_code == 400
    assert error["code"] == "prompt_not_found"
    assert error["param"] == "X-Tomato-Prompt"
    assert message in error["message"]
    assert not provider.called


@respx.mock
@pytest.mark.parametrize(
    ("variables", "message"),
    [
        ({"brand": "Tomato"}, "'order_id' is a required property"),
        ({**GOOD, "extra": 1}, "Additional properties are not allowed"),
        ({"brand": "Tomato", "order_id": "4521"}, "$.order_id: '4521' is not of type 'integer'"),
        (["Tomato", 4521], "must be a JSON object"),
    ],
)
async def test_bad_variables_are_refused_before_any_provider(
    start_gateway: StartGateway, issue_key: Callable[..., str], variables: Any, message: str
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_body(variables),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": "support"}),
        )

    error = response.json()["error"]
    assert response.status_code == 400
    assert error["code"] == "prompt_variables_invalid"
    assert error["param"] == "tomato_variables"
    assert message in error["message"]
    assert not provider.called


@respx.mock
async def test_placeholders_inside_values_stay_literal(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        await http.post(
            "/v1/chat/completions",
            json=_body({"brand": "{{order_id}}", "order_id": 7}),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": "support"}),
        )

    assert _sent(provider)["messages"][0]["content"] == "You help {{order_id}} customers."


@respx.mock
async def test_personal_data_in_variables_is_redacted(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai()
    team = _team(guardrails=GuardrailPolicy(pii=PiiMode.REDACT))

    async with start_gateway(team, **SLOW_REDIS) as http:
        response = await http.post(
            "/v1/chat/completions",
            json=_body({"brand": "asha@example.com", "order_id": 1}),
            headers=_headers(issue_key, **{"X-Tomato-Prompt": "support"}),
        )

    assert response.status_code == 200, response.text
    assert _sent(provider)["messages"][0]["content"] == "You help [EMAIL_1] customers."


@respx.mock
async def test_variables_without_a_prompt_and_empty_messages_are_refused(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = _mock_openai()

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        orphan = await http.post(
            "/v1/chat/completions",
            json=_body(GOOD, [{"role": "user", "content": "Hi"}]),
            headers=_headers(issue_key),
        )
        empty = await http.post("/v1/chat/completions", json=_body(), headers=_headers(issue_key))

    assert (orphan.status_code, orphan.json()["error"]["param"]) == (400, "tomato_variables")
    assert (empty.status_code, empty.json()["error"]["param"]) == (400, "messages")
    assert not provider.called


@respx.mock
async def test_promotion_is_served_from_the_next_request_without_a_restart(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    provider = _mock_openai()
    headers = _headers(issue_key, **{"X-Tomato-Prompt": "support"})

    async with start_gateway(_team(production=1), **SLOW_REDIS) as http:
        before = await http.post("/v1/chat/completions", json=_body(GOOD), headers=headers)
        # What the gateway does when the control plane's update arrives over pub/sub.
        store = http._transport.app.state.gateway.config_store  # type: ignore[attr-defined]
        promoted = _team(production=2)
        await redis.set(team_config_key(promoted.team_id), promoted.model_dump_json())
        store._apply_message(
            ConfigUpdate(update=TeamConfigUpdate(config=promoted)).model_dump_json()
        )
        after = await http.post("/v1/chat/completions", json=_body(GOOD), headers=headers)

    assert (before.status_code, after.status_code) == (200, 200)
    assert not _sent(provider, 0)["messages"][0]["content"].endswith("Be brief.")
    assert _sent(provider, 1)["messages"][0]["content"].endswith("Be brief.")
    assert [trace.prompt_version for trace in await _traces(redis, 2)] == [1, 2]


@respx.mock
async def test_session_id_is_traced_and_checked(
    start_gateway: StartGateway, issue_key: Callable[..., str], redis: Redis
) -> None:
    _mock_openai()
    chat = _body(messages=[{"role": "user", "content": "Hi"}])

    async with start_gateway(_team(), **SLOW_REDIS) as http:
        good = await http.post(
            "/v1/chat/completions",
            json=chat,
            headers=_headers(issue_key, **{"X-Tomato-Session-Id": "chat_42-a"}),
        )
        bad = await http.post(
            "/v1/chat/completions",
            json=chat,
            headers=_headers(issue_key, **{"X-Tomato-Session-Id": "has space"}),
        )

    assert good.status_code == 200
    assert (bad.status_code, bad.json()["error"]["param"]) == (400, "X-Tomato-Session-Id")
    assert [trace.session_id for trace in await _traces(redis, 2)] == ["chat_42-a", ""]


ORDER_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "status",
        "schema": {
            "type": "object",
            "properties": {"status": {"type": "string"}},
            "required": ["status"],
        },
    },
}


@respx.mock
async def test_versions_answer_format_is_applied_and_checked_unless_the_caller_sets_one(
    start_gateway: StartGateway, issue_key: Callable[..., str]
) -> None:
    provider = respx.post(OPENAI_URL).mock(
        return_value=httpx.Response(
            200, content=orjson.dumps(_completion('{"status": "on the way"}'))
        )
    )
    json_version = _version("You help {{brand}} customers.").model_copy(
        update={"response_format": ORDER_FORMAT}
    )
    prompt = SUPPORT.model_copy(update={"versions": {**SUPPORT.versions, 3: json_version}})
    team = _team().model_copy(update={"prompts": {"support": prompt}})
    headers = _headers(issue_key, **{"X-Tomato-Prompt": "support@v3"})

    async with start_gateway(team, **SLOW_REDIS) as http:
        from_version = await http.post("/v1/chat/completions", json=_body(GOOD), headers=headers)
        own = await http.post(
            "/v1/chat/completions",
            json={**_body(GOOD), "response_format": {"type": "json_object"}},
            headers=headers,
        )

    assert from_version.status_code == own.status_code == 200
    assert from_version.headers["X-Tomato-Schema"] == "valid"
    assert _sent(provider, 0)["response_format"] == ORDER_FORMAT
    assert _sent(provider, 1)["response_format"] == {"type": "json_object"}
