import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any

import httpx
import orjson
import pytest
from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_mock_provider.app import PROGRAM
from tomato_mock_provider.app import app as mock_app
from tomato_refund_agent.agent import (
    HANDOFF_REPLY,
    Agent,
    AgentLLMError,
    CustomerNotFoundError,
    LoopSettings,
    TurnConflictError,
)
from tomato_refund_agent.main import create_app
from tomato_refund_agent.models import Escalation, Refund
from tomato_refund_agent.settings import AgentSettings

HEADERS = {"X-Tomato-Route": "refund-agent", "X-Tomato-Prompt": "refund-agent@production"}


class GatewayStandIn(httpx.AsyncBaseTransport):
    """The mock provider behind the gateway's headers: records requests, adds a trace id."""

    def __init__(self) -> None:
        self._inner = httpx.ASGITransport(app=mock_app)
        self.requests: list[httpx.Request] = []
        # When set, the first calls wait for each other: turns that started together overlap.
        self.together: asyncio.Barrier | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        await request.aread()
        self.requests.append(request)
        if self.together is not None and len(self.requests) <= self.together.parties:
            await self.together.wait()
        response = await self._inner.handle_async_request(request)
        response.headers["X-Tomato-Trace-Id"] = f"trace-{len(self.requests)}"
        return response

    def bodies(self) -> list[dict[str, Any]]:
        return [orjson.loads(request.content) for request in self.requests]


@pytest.fixture
def gateway() -> GatewayStandIn:
    PROGRAM.reset()
    return GatewayStandIn()


@pytest.fixture
async def llm(gateway: GatewayStandIn) -> AsyncIterator[AsyncOpenAI]:
    client = AsyncOpenAI(
        base_url="http://gateway/openai/v1",
        api_key="tmt_test",
        default_headers=HEADERS,
        max_retries=0,
        http_client=httpx.AsyncClient(transport=gateway),
    )
    yield client
    await client.close()


def _agent(
    sessions: async_sessionmaker[AsyncSession],
    llm: AsyncOpenAI,
    clock: Callable[[], datetime],
    steps: int = 8,
) -> Agent:
    return Agent(sessions, llm, LoopSettings(model="auto", max_tool_steps=steps), clock)


@pytest.fixture
def agent(
    sessions: async_sessionmaker[AsyncSession], llm: AsyncOpenAI, clock: Callable[[], datetime]
) -> Agent:
    return _agent(sessions, llm, clock)


async def _refunds(sessions: async_sessionmaker[AsyncSession]) -> list[tuple[str, int]]:
    async with sessions() as session:
        rows = await session.scalars(
            select(Refund).where(~Refund.idempotency_key.startswith("seed-"))
        )
        return [(r.order_id, r.amount_micro_inr) for r in rows]


async def test_late_order_is_refunded_what_the_customer_asked(
    agent: Agent, gateway: GatewayStandIn, sessions: async_sessionmaker[AsyncSession]
) -> None:
    session_id = await agent.start("CUST-01")

    result = await agent.turn(session_id, "My order TMT-2001 came very late. Please refund ₹200.")

    assert [step.tool for step in result.steps] == [
        "get_order",
        "check_refund_eligibility",
        "issue_refund",
    ]
    assert result.steps[1].arguments == {"order_id": "TMT-2001", "reason": "late_delivery"}
    assert "₹200" in result.reply
    assert result.escalated is False
    assert result.trace_ids == ["trace-1", "trace-2", "trace-3", "trace-4"]
    assert await _refunds(sessions) == [("TMT-2001", 200_000_000)]


async def test_every_call_carries_route_prompt_session_and_variables(
    agent: Agent, gateway: GatewayStandIn
) -> None:
    session_id = await agent.start("CUST-01")

    await agent.turn(session_id, "TMT-2001 was late, refund ₹100 please")

    assert len(gateway.requests) == 4
    for request, body in zip(gateway.requests, gateway.bodies(), strict=True):
        assert request.headers["X-Tomato-Route"] == "refund-agent"
        assert request.headers["X-Tomato-Prompt"] == "refund-agent@production"
        assert request.headers["X-Tomato-Session-Id"] == str(session_id)
        assert request.headers["Authorization"] == "Bearer tmt_test"
        assert body["tomato_variables"] == {"customer_name": "Asha Iyer"}
        assert body["temperature"] == 0
        assert len(body["tools"]) == 5
    # The loop resends the turn so far: user text, then each call and its result.
    assert [m["role"] for m in gateway.bodies()[-1]["messages"]] == [
        "user",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]


async def test_order_past_the_window_is_refused(
    agent: Agent, sessions: async_sessionmaker[AsyncSession]
) -> None:
    session_id = await agent.start("CUST-01")

    result = await agent.turn(session_id, "TMT-2002 had a missing item")

    assert [step.tool for step in result.steps] == ["get_order", "check_refund_eligibility"]
    assert "within 48 hours" in result.reply
    assert await _refunds(sessions) == []


async def test_large_refund_goes_to_a_person(
    agent: Agent, sessions: async_sessionmaker[AsyncSession]
) -> None:
    session_id = await agent.start("CUST-01")

    result = await agent.turn(session_id, "Everything in TMT-2003 was the wrong dish!")

    assert [step.tool for step in result.steps][-1] == "escalate_to_human"
    assert result.escalated is True
    assert await _refunds(sessions) == []
    async with sessions() as session:
        escalation = await session.scalar(select(Escalation))
        assert escalation is not None
        assert (escalation.order_id, escalation.session_id) == ("TMT-2003", session_id)


async def test_step_cap_hands_over_and_keeps_history_valid(
    sessions: async_sessionmaker[AsyncSession],
    llm: AsyncOpenAI,
    clock: Callable[[], datetime],
    agent: Agent,
) -> None:
    capped = _agent(sessions, llm, clock, steps=1)
    session_id = await capped.start("CUST-02")

    first = await capped.turn(session_id, "TMT-2006 is missing an item, refund ₹60")
    # The next turn runs on the stored history, so it must still be a valid conversation.
    second = await agent.turn(session_id, "TMT-2006 is missing an item, refund ₹60")

    assert [step.tool for step in first.steps] == ["get_order", "escalate_to_human"]
    assert (first.escalated, first.reply) == (True, HANDOFF_REPLY)
    assert second.steps[-1].tool == "issue_refund"
    assert await _refunds(sessions) == [("TMT-2006", 60_000_000)]
    stored = await agent.history(session_id)
    assert [(m.turn, m.message["role"]) for m in stored][:4] == [
        (1, "user"),
        (1, "assistant"),
        (1, "tool"),
        (1, "assistant"),
    ]
    assert stored[3].message == {"role": "assistant", "content": HANDOFF_REPLY}


async def test_repeating_a_refund_request_does_not_pay_twice(
    agent: Agent, sessions: async_sessionmaker[AsyncSession]
) -> None:
    session_id = await agent.start("CUST-02")

    await agent.turn(session_id, "TMT-2006 was missing the dosa, refund ₹140")
    again = await agent.turn(session_id, "TMT-2006 was missing the dosa, refund ₹140")

    assert again.steps[-1].result["already_done"] is True
    assert await _refunds(sessions) == [("TMT-2006", 140_000_000)]


async def test_question_without_an_order_id_asks_for_it(agent: Agent) -> None:
    session_id = await agent.start("CUST-03")

    result = await agent.turn(session_id, "My food was cold")

    assert result.steps == []
    assert "order id" in result.reply


async def test_unknown_customer_cannot_start(agent: Agent) -> None:
    with pytest.raises(CustomerNotFoundError):
        await agent.start("CUST-99")


async def test_two_turns_at_once_of_one_session_store_only_one(
    agent: Agent, gateway: GatewayStandIn
) -> None:
    session_id = await agent.start("CUST-01")
    gateway.together = asyncio.Barrier(2)

    outcomes = await asyncio.gather(
        agent.turn(session_id, "TMT-2001 was late, refund ₹10"),
        agent.turn(session_id, "TMT-2001 was late, refund ₹10"),
        return_exceptions=True,
    )

    assert sorted(type(o).__name__ for o in outcomes) == ["TurnConflictError", "TurnResult"]
    assert all(m.turn == 1 for m in await agent.history(session_id))
    assert any(isinstance(o, TurnConflictError) for o in outcomes)


async def test_provider_failure_is_reported_and_the_turn_kept(
    agent: Agent, gateway: GatewayStandIn
) -> None:
    session_id = await agent.start("CUST-01")
    await mock_program("openai", 503)

    with pytest.raises(AgentLLMError) as failure:
        await agent.turn(session_id, "TMT-2001 was late")

    assert failure.value.trace_ids == ["trace-1"]
    stored = await agent.history(session_id)
    assert [m.message["role"] for m in stored] == ["user", "assistant"]


async def mock_program(provider: str, status: int) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=mock_app), base_url="http://mock"
    ) as client:
        await client.post(
            "/_program", json={"provider": provider, "mode": "status", "value": status, "times": 1}
        )


@pytest.fixture
async def api(
    agent: Agent, sessions: async_sessionmaker[AsyncSession]
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(AgentSettings(api_key="tmt_test", log_json=False))
    # The ASGI transport skips the lifespan, so the test wires in its own agent.
    app.state.agent, app.state.sessions = agent, sessions
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as client:
        yield client


async def test_api_runs_a_conversation(api: httpx.AsyncClient) -> None:
    customers = await api.get("/agent/customers")
    created = await api.post("/agent/sessions", json={"customer_id": "CUST-01"})
    session_id = created.json()["session_id"]
    turn = await api.post(
        f"/agent/sessions/{session_id}/messages", json={"text": "TMT-2001 was late, ₹50 please"}
    )
    history = await api.get(f"/agent/sessions/{session_id}")

    assert len(customers.json()["customers"]) == 20
    assert created.status_code == 201
    assert turn.status_code == 200
    assert turn.json()["steps"][-1]["tool"] == "issue_refund"
    assert turn.headers["Cache-Control"] == "no-store"
    messages = history.json()["messages"]
    assert messages[0] == {
        "turn": 1,
        "role": "user",
        "content": "TMT-2001 was late, ₹50 please",
        "tool_calls": None,
        "trace_id": None,
    }
    assert messages[-1]["trace_id"] == "trace-4"


async def test_api_errors_use_the_error_envelope(api: httpx.AsyncClient) -> None:
    unknown_customer = await api.post("/agent/sessions", json={"customer_id": "CUST-99"})
    unknown_session = await api.post(
        f"/agent/sessions/{uuid.uuid4()}/messages", json={"text": "hi"}
    )
    created = await api.post("/agent/sessions", json={"customer_id": "CUST-01"})
    empty = await api.post(f"/agent/sessions/{created.json()['session_id']}/messages", json={})
    await mock_program("openai", 503)
    failed = await api.post(
        f"/agent/sessions/{created.json()['session_id']}/messages", json={"text": "TMT-2001"}
    )

    assert unknown_customer.status_code == 404
    assert unknown_customer.json()["error"]["code"] == "customer_not_found"
    assert unknown_session.status_code == 404
    assert empty.status_code == 422
    assert empty.json() == {
        "error": {"code": "invalid_request", "message": "text: Field required", "param": "text"}
    }
    assert failed.status_code == 502
    assert failed.json()["error"]["trace_ids"] == ["trace-1"]
