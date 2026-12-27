"""The meaning layer of the response cache seen through the chat endpoint (M4b "done when")."""

import asyncio
import math
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Any

import httpx
import orjson
import pytest
import respx
from prometheus_client import REGISTRY
from redis.asyncio import Redis

from tomato_common.projection import CachePolicy, RoutePolicy, TeamConfig, team_config_key
from tomato_common.traces import TRACE_FIELD, TRACE_STREAM, CacheStatus, TraceEvent

pytestmark = pytest.mark.integration

OPENAI_URL = "https://openai.test/v1/chat/completions"
TEI_URL = "http://tei.test/embed"
QUESTION = "How do I cancel my order?"
REWORDED = "How can I cancel my order please?"
ANSWER = "Open the order and press Cancel."
TEAM = TeamConfig(
    version=1,
    team_id="team-1",
    org_id="org-1",
    is_active=True,
    routes={"default": RoutePolicy(), "support": RoutePolicy()},
)
StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


class Tei:
    """An embedding server that gives a reworded question the similarity a test asks for."""

    def __init__(self) -> None:
        self.similarity = 0.97
        self.route = respx.post(TEI_URL).mock(side_effect=self._reply)

    def _reply(self, request: httpx.Request) -> httpx.Response:
        (text,) = orjson.loads(request.content)["inputs"]
        if text == f"query: {QUESTION}":
            return httpx.Response(200, json=[[1.0, 0.0]])
        return httpx.Response(200, json=[[self.similarity, math.sqrt(1 - self.similarity**2)]])


@pytest.fixture
def mocked() -> Any:
    with respx.mock:
        yield


@pytest.fixture
def tei(mocked: None) -> Tei:
    return Tei()


@pytest.fixture
def provider(mocked: None) -> respx.Route:
    completion = {
        "id": "chatcmpl-provider",
        "object": "chat.completion",
        "created": 1,
        "model": "gpt-4.1-mini",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": ANSWER},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13},
    }
    return respx.post(OPENAI_URL).mock(return_value=httpx.Response(200, json=completion))


@pytest.fixture
def semantic_gateway(start_gateway: StartGateway, redis_url: str) -> StartGateway:
    def start(team: TeamConfig = TEAM, **overrides: Any) -> Any:
        settings = {
            "redis_cache_url": redis_url,
            # The local stand-in Redis is slower than the production timeouts allow.
            "redis_cache_timeout_s": 2.0,
            "trace_emit_timeout_s": 2.0,
            "tei_url": "http://tei.test",
            "tei_timeout_s": 2.0,
            **overrides,
        }
        return start_gateway(team, **settings)

    return start


@pytest.fixture
async def gateway(semantic_gateway: StartGateway) -> AsyncIterator[httpx.AsyncClient]:
    async with semantic_gateway() as http:
        yield http


@pytest.fixture
def auth(issue_key: Callable[..., str]) -> dict[str, str]:
    return {"Authorization": f"Bearer {issue_key()}"}


async def _ask(
    http: httpx.AsyncClient, auth: dict[str, str], question: str = QUESTION, **extra: Any
) -> httpx.Response:
    headers = {**auth, **extra.pop("headers", {})}
    body = {"model": "auto", "messages": [{"role": "user", "content": question}], **extra}
    response = await http.post("/v1/chat/completions", json=body, headers=headers)
    assert response.status_code == 200, response.text
    return response


async def _entries(redis: Redis, count: int = 1) -> list[bytes]:
    """The meaning layer's keys, once the background write has landed."""
    keys: list[bytes] = []
    for _ in range(200):
        keys = [key async for key in redis.scan_iter("cache:m:*")]
        if len(keys) >= count:
            break
        await asyncio.sleep(0.01)
    assert len(keys) == count
    return keys


def _lookups(result: str) -> float:
    labels = {"team": "team-1", "layer": "semantic", "result": result}
    return REGISTRY.get_sample_value("cache_requests_total", labels) or 0.0


async def test_reworded_question_is_served_without_a_provider_call(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    hits_before = _lookups("hit")
    first = await _ask(gateway, auth)
    await _entries(redis)

    hit = await _ask(gateway, auth, REWORDED)

    assert first.headers["x-tomato-cache"] == CacheStatus.MISS
    assert hit.headers["x-tomato-cache"] == CacheStatus.SEMANTIC
    assert hit.headers["x-tomato-attempts"] == "0"
    assert hit.json()["choices"][0]["message"]["content"] == ANSWER
    assert provider.call_count == 1
    assert _lookups("hit") == hits_before + 1


async def test_reworded_question_is_replayed_as_a_stream(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)

    hit = await _ask(gateway, auth, REWORDED, stream=True)

    assert hit.headers["x-tomato-cache"] == CacheStatus.SEMANTIC
    assert hit.text.endswith("data: [DONE]\n\n")


async def test_exact_repeat_never_asks_the_embedding_server(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)
    calls_for_the_write = tei.route.call_count

    hit = await _ask(gateway, auth)

    assert hit.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert tei.route.call_count == calls_for_the_write == 1


@pytest.mark.parametrize(
    ("threshold", "status"), [(0.96, CacheStatus.SEMANTIC), (0.98, CacheStatus.MISS)]
)
async def test_route_threshold_decides_whether_a_wording_is_close_enough(
    semantic_gateway: StartGateway,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
    threshold: float,
    status: CacheStatus,
) -> None:
    route = RoutePolicy(cache=CachePolicy(threshold=threshold))
    team = TEAM.model_copy(update={"routes": {"default": route}})
    async with semantic_gateway(team) as http:
        await _ask(http, auth)
        await _entries(redis)

        assert (await _ask(http, auth, REWORDED)).headers["x-tomato-cache"] == status


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Refund order 4521", "Refund order 4512"),
        ("Cancel my order", "Don't cancel my order"),
        ("Fly from Delhi to Mumbai", "Fly from Mumbai to Delhi"),
        ("Is the pizza vegetarian?", "Is the chicken pizza vegetarian?"),
    ],
    ids=["order-number", "negation", "word-order", "added-word"],
)
async def test_look_alike_question_misses_however_similar_the_model_finds_it(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
    first: str,
    second: str,
) -> None:
    tei.similarity = 1.0
    await _ask(gateway, auth, first)
    await _entries(redis)

    other = await _ask(gateway, auth, second)

    assert other.headers["x-tomato-cache"] == CacheStatus.MISS
    assert provider.call_count == 2


async def test_another_teams_reworded_question_misses(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    issue_key: Callable[..., str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    other_team = TEAM.model_copy(update={"team_id": "team-2"})
    await redis.set(team_config_key("team-2"), other_team.model_dump_json())
    await _ask(gateway, auth)
    await _entries(redis)

    other = await _ask(
        gateway, {"Authorization": f"Bearer {issue_key(team_id='team-2')}"}, REWORDED
    )

    assert other.headers["x-tomato-cache"] == CacheStatus.MISS
    assert provider.call_count == 2


@pytest.mark.parametrize(
    "context",
    [
        {
            "messages": [
                {"role": "system", "content": "Answer in Hindi."},
                {"role": "user", "content": REWORDED},
            ]
        },
        {
            "messages": [
                {"role": "user", "content": "Hi"},
                {"role": "assistant", "content": "Hello!"},
                {"role": "user", "content": REWORDED},
            ]
        },
        {"headers": {"X-Tomato-Route": "support"}},
        {"max_tokens": 5},
    ],
    ids=["system-prompt", "earlier-turn", "route", "answer-length"],
)
async def test_reworded_question_in_another_context_misses(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
    context: dict[str, Any],
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)

    other = await _ask(gateway, auth, REWORDED, **context)

    assert other.headers["x-tomato-cache"] == CacheStatus.MISS


async def test_route_can_turn_meaning_match_off_and_keep_exact_matches(
    semantic_gateway: StartGateway,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    route = RoutePolicy(cache=CachePolicy(semantic=False))
    async with semantic_gateway(TEAM.model_copy(update={"routes": {"default": route}})) as http:
        await _ask(http, auth)
        await asyncio.sleep(0.1)

        assert (await _ask(http, auth)).headers["x-tomato-cache"] == CacheStatus.EXACT
        assert (await _ask(http, auth, REWORDED)).headers["x-tomato-cache"] == CacheStatus.MISS

    assert await _entries(redis, count=0) == []
    assert not tei.route.called


async def test_no_cache_header_skips_the_meaning_layer(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)

    fresh = await _ask(gateway, auth, REWORDED, headers={"X-Tomato-Cache-Control": "no-cache"})

    assert fresh.headers["x-tomato-cache"] == CacheStatus.BYPASS
    assert provider.call_count == 2


async def test_entry_uses_the_route_ttl(
    semantic_gateway: StartGateway,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    route = RoutePolicy(cache=CachePolicy(ttl_s=120))
    async with semantic_gateway(TEAM.model_copy(update={"routes": {"default": route}})) as http:
        await _ask(http, auth)
        (key,) = await _entries(redis)

    assert 115 <= await redis.ttl(key) <= 120


@pytest.mark.parametrize(
    "failure", [httpx.ConnectError("down"), httpx.ReadTimeout("slow")], ids=["down", "slow"]
)
async def test_embedding_server_outage_leaves_requests_and_exact_matches_working(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
    failure: httpx.HTTPError,
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)
    errors_before = _lookups("error")
    tei.route.mock(side_effect=failure)

    reworded = await _ask(gateway, auth, REWORDED)
    repeat = await _ask(gateway, auth)

    assert reworded.headers["x-tomato-cache"] == CacheStatus.MISS
    assert reworded.json()["choices"][0]["message"]["content"] == ANSWER
    assert repeat.headers["x-tomato-cache"] == CacheStatus.EXACT
    assert _lookups("error") == errors_before + 1


async def test_unreadable_entry_is_a_miss(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    await _ask(gateway, auth)
    (key,) = await _entries(redis)
    await redis.set(key, b"not an entry")

    assert (await _ask(gateway, auth, REWORDED)).headers["x-tomato-cache"] == CacheStatus.MISS


async def test_hit_is_free_and_traced_with_its_similarity(
    gateway: httpx.AsyncClient,
    auth: dict[str, str],
    redis: Redis,
    tei: Tei,
    provider: respx.Route,
) -> None:
    await _ask(gateway, auth)
    await _entries(redis)
    hit = await _ask(gateway, auth, REWORDED)

    traces: dict[str, TraceEvent] = {}
    for _ in range(200):
        entries = await redis.xrange(TRACE_STREAM)
        events = [TraceEvent.decode(fields[TRACE_FIELD.encode()]) for _, fields in entries]
        traces = {event.trace_id: event for event in events}
        if len(traces) == 2:
            break
        await asyncio.sleep(0.01)

    trace = traces[hit.headers["x-tomato-trace-id"]]
    assert trace.cache is CacheStatus.SEMANTIC
    assert trace.cache_similarity == pytest.approx(0.97)
    assert (trace.cost_micro_inr, trace.saved_micro_inr, trace.attempts) == (0, 13, ())
