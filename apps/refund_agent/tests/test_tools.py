import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

import orjson
import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.money import MICRO_INR_PER_INR
from tomato_refund_agent.models import Escalation, Refund
from tomato_refund_agent.rules import REFUND_WINDOW, eligibility
from tomato_refund_agent.seed import demo_orders
from tomato_refund_agent.tools import TOOL_SPECS, OrderTools

ToolsFor = Callable[[str], Awaitable[OrderTools]]
RUPEE = MICRO_INR_PER_INR
NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _rule(**overrides: object) -> tuple[bool, str, int]:
    facts: dict[str, object] = {
        "status": "delivered",
        "delivered_at": NOW - timedelta(hours=3),
        "total_micro_inr": 500 * RUPEE,
        "refunded_micro_inr": 0,
        "reason": "late_delivery",
        "now": NOW,
    } | overrides
    verdict = eligibility(**facts)  # type: ignore[arg-type]
    return verdict.eligible, verdict.reason, verdict.max_refund_micro_inr


def test_eligible_order_may_refund_what_is_left() -> None:
    assert _rule(refunded_micro_inr=200 * RUPEE) == (True, "", 300 * RUPEE)


@pytest.mark.parametrize(
    ("overrides", "why"),
    [
        ({"reason": "changed_my_mind"}, "the reason must be one of"),
        ({"status": "out_for_delivery", "delivered_at": None}, "not been delivered"),
        ({"delivered_at": NOW - REFUND_WINDOW - timedelta(seconds=1)}, "within 48 hours"),
        ({"refunded_micro_inr": 500 * RUPEE}, "refunded in full"),
    ],
)
def test_each_rule_denies_with_a_reason(overrides: dict[str, object], why: str) -> None:
    eligible, reason, most = _rule(**overrides)
    assert (eligible, most) == (False, 0)
    assert why in reason


def test_window_includes_its_last_moment() -> None:
    assert _rule(delivered_at=NOW - REFUND_WINDOW)[0] is True


def test_tool_specs_name_every_tool_once() -> None:
    names = [spec["function"]["name"] for spec in TOOL_SPECS]
    assert sorted(names) == sorted(set(names))
    assert {"get_order", "check_refund_eligibility", "issue_refund"} <= set(names)


def test_seed_has_about_sixty_orders_with_unique_ids() -> None:
    ids = [order.id for order in demo_orders()]
    assert len(ids) == len(set(ids)) >= 60


async def test_order_of_another_customer_is_not_found(tools_for: ToolsFor) -> None:
    tools = await tools_for("CUST-02")

    order = await tools.call("get_order", '{"order_id": "TMT-2001"}')
    refund = await tools.call(
        "issue_refund",
        orjson.dumps(
            {
                "order_id": "TMT-2001",
                "amount_inr": "100",
                "reason": "late_delivery",
                "idempotency_key": "TMT-2001-late",
            }
        ).decode(),
    )

    assert order == {"error": "order TMT-2001 not found"}
    assert refund == {"error": "order TMT-2001 not found"}


async def test_get_order_reports_lateness_and_earlier_refunds(tools_for: ToolsFor) -> None:
    tools = await tools_for("CUST-02")

    order = await tools.call("get_order", '{"order_id": "TMT-2005"}')

    assert order["total_inr"] == 580
    assert order["refunded_inr"] == 300
    assert [item["name"] for item in order["items"]] == ["Chole bhature", "Rasmalai"]


async def test_bad_arguments_and_unknown_tools_come_back_as_errors(tools_for: ToolsFor) -> None:
    tools = await tools_for("CUST-01")

    assert "invalid arguments" in (await tools.call("get_order", "{not json"))["error"]
    assert "invalid arguments" in (await tools.call("get_order", '{"id": 1}'))["error"]
    assert await tools.call("drop_tables", "{}") == {"error": "unknown tool 'drop_tables'"}


def _refund(order_id: str, amount: str, key: str, reason: str = "late_delivery") -> str:
    payload = {"order_id": order_id, "amount_inr": amount, "reason": reason, "idempotency_key": key}
    return orjson.dumps(payload).decode()


async def _refund_total(sessions: async_sessionmaker[AsyncSession], order_id: str) -> int:
    async with sessions() as session:
        total = await session.scalar(
            select(func.coalesce(func.sum(Refund.amount_micro_inr), 0)).where(
                Refund.order_id == order_id
            )
        )
        return int(total or 0)


async def test_refund_is_idempotent_on_its_key(
    tools_for: ToolsFor, sessions: async_sessionmaker[AsyncSession]
) -> None:
    tools = await tools_for("CUST-01")

    first = await tools.call("issue_refund", _refund("TMT-2001", "150.50", "TMT-2001-late"))
    again = await tools.call("issue_refund", _refund("TMT-2001", "150.50", "TMT-2001-late"))
    reused = await tools.call("issue_refund", _refund("TMT-2001", "99", "TMT-2001-late"))

    assert first["already_done"] is False
    assert first["amount_inr"] == 150.5
    assert again == {**first, "already_done": True}
    assert "already used" in reused["error"]
    assert await _refund_total(sessions, "TMT-2001") == 150_500_000


async def test_refund_cannot_pass_what_is_left(tools_for: ToolsFor) -> None:
    tools = await tools_for("CUST-02")

    too_much = await tools.call("issue_refund", _refund("TMT-2005", "281", "TMT-2005-a"))
    exact = await tools.call("issue_refund", _refund("TMT-2005", "280", "TMT-2005-b"))
    after = await tools.call("issue_refund", _refund("TMT-2005", "1", "TMT-2005-c"))

    assert too_much == {"error": "at most ₹280 can still be refunded on this order"}
    assert exact["amount_inr"] == 280
    assert after == {"error": "not refundable: the order has already been refunded in full"}


async def test_refund_rechecks_every_rule(tools_for: ToolsFor) -> None:
    tools = await tools_for("CUST-01")

    expired = await tools.call("issue_refund", _refund("TMT-2002", "10", "TMT-2002-late"))
    big = await tools.call("issue_refund", _refund("TMT-2003", "1001", "TMT-2003-late"))
    bad_reason = await tools.call(
        "issue_refund", _refund("TMT-2001", "10", "TMT-2001-why", reason="changed_my_mind")
    )

    assert "within 48 hours" in expired["error"]
    assert "escalate_to_human" in big["error"]
    assert "reason must be one of" in bad_reason["error"]


async def test_concurrent_refunds_never_pass_the_order_total(
    tools_for: ToolsFor, sessions: async_sessionmaker[AsyncSession]
) -> None:
    tools = await tools_for("CUST-02")

    # Open the connections first: otherwise each call connects in turn and they never overlap.
    async def hold_a_connection() -> None:
        async with sessions() as session:
            await session.execute(text("SELECT pg_sleep(0.05)"))

    await asyncio.gather(*(hold_a_connection() for _ in range(10)))
    # ₹280 is left on TMT-2005: of ten ₹200 refunds at once, only one can fit.
    results = await asyncio.gather(
        *(
            tools.call("issue_refund", _refund("TMT-2005", "200", f"TMT-2005-race-{n}"))
            for n in range(10)
        )
    )

    assert sum("refund_id" in result for result in results) == 1
    assert await _refund_total(sessions, "TMT-2005") == 500 * RUPEE


async def test_escalation_is_recorded_for_the_session(
    tools_for: ToolsFor, sessions: async_sessionmaker[AsyncSession]
) -> None:
    tools = await tools_for("CUST-01")

    ticket = await tools.call(
        "escalate_to_human", '{"order_id": "TMT-2003", "summary": "Wants ₹2,440 back."}'
    )
    stranger = await tools.call("escalate_to_human", '{"order_id": "TMT-2004", "summary": "x"}')

    async with sessions() as session:
        stored = await session.scalars(select(Escalation))
        assert [(e.order_id, e.summary) for e in stored] == [("TMT-2003", "Wants ₹2,440 back.")]
    assert "ticket_id" in ticket
    assert stranger == {"error": "order TMT-2004 not found"}
