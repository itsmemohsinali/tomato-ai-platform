"""The agent's tools, bound to one customer.

The customer is never a tool argument: it comes from the session, and every query filters by
it, so an order of another customer is simply "not found", whatever the model asks.
"""

import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import orjson
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.ids import new_id
from tomato_common.money import MICRO_INR_PER_INR, inr_to_micro_inr
from tomato_refund_agent.models import Escalation, Order, OrderItem, Refund
from tomato_refund_agent.rules import ESCALATION_ABOVE_MICRO_INR, ReasonCategory, eligibility

MAX_ORDERS_LISTED = 20


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GetCustomerOrders(_Args):
    limit: int = Field(default=5, ge=1, le=MAX_ORDERS_LISTED)


class GetOrder(_Args):
    order_id: str = Field(min_length=1, max_length=16)


class CheckRefundEligibility(_Args):
    order_id: str = Field(min_length=1, max_length=16)
    reason: str = Field(min_length=1, max_length=32)


class IssueRefund(_Args):
    order_id: str = Field(min_length=1, max_length=16)
    amount_inr: Decimal = Field(gt=0, le=100_000, decimal_places=2)
    reason: str = Field(min_length=1, max_length=32)
    idempotency_key: str = Field(min_length=8, max_length=100)


class EscalateToHuman(_Args):
    order_id: str | None = Field(default=None, min_length=1, max_length=16)
    summary: str = Field(min_length=1, max_length=1000)


def _function(name: str, description: str, args: type[_Args]) -> dict[str, Any]:
    schema = args.model_json_schema()
    schema.pop("title", None)
    for spec in schema.get("properties", {}).values():
        spec.pop("title", None)
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": schema},
    }


_REASONS = ", ".join(ReasonCategory)
TOOL_ARGS: dict[str, type[_Args]] = {
    "get_customer_orders": GetCustomerOrders,
    "get_order": GetOrder,
    "check_refund_eligibility": CheckRefundEligibility,
    "issue_refund": IssueRefund,
    "escalate_to_human": EscalateToHuman,
}
TOOL_SPECS: list[dict[str, Any]] = [
    _function("get_customer_orders", "The customer's most recent orders.", GetCustomerOrders),
    _function("get_order", "One order of the customer, with items and refunds.", GetOrder),
    _function(
        "check_refund_eligibility",
        f"Whether the order can be refunded, and up to how much. Reasons: {_REASONS}.",
        CheckRefundEligibility,
    ),
    _function(
        "issue_refund",
        "Refund the customer. Re-checks eligibility. Refunds above ₹1,000 are refused: "
        "escalate those. Reuse the same idempotency_key when retrying.",
        IssueRefund,
    ),
    _function("escalate_to_human", "Hand the case to a support colleague.", EscalateToHuman),
]


def _inr(micro_inr: int) -> int | float:
    rupees = Decimal(micro_inr) / MICRO_INR_PER_INR
    return int(rupees) if rupees == rupees.to_integral_value() else float(rupees)


def _error(message: str) -> dict[str, Any]:
    return {"error": message}


class OrderTools:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        customer_id: str,
        session_id: uuid.UUID,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._customer_id = customer_id
        self._session_id = session_id
        self._clock = clock

    async def call(self, name: str, arguments: str) -> dict[str, Any]:
        """Run one tool call from the model; every failure is returned as `{"error": ...}` so
        the model can read it and recover."""
        args_type = TOOL_ARGS.get(name)
        if args_type is None:
            return _error(f"unknown tool '{name}'")
        try:
            args = args_type.model_validate(orjson.loads(arguments or "{}"))
        except (orjson.JSONDecodeError, ValidationError) as exc:
            return _error(f"invalid arguments for {name}: {exc}")
        match args:
            case GetCustomerOrders():
                return await self.get_customer_orders(args)
            case GetOrder():
                return await self.get_order(args)
            case CheckRefundEligibility():
                return await self.check_refund_eligibility(args)
            case IssueRefund():
                return await self.issue_refund(args)
            case EscalateToHuman():
                return await self.escalate_to_human(args)
        return _error(f"unknown tool '{name}'")

    async def get_customer_orders(self, args: GetCustomerOrders) -> dict[str, Any]:
        async with self._sessions() as session:
            orders = await session.scalars(
                select(Order)
                .where(Order.customer_id == self._customer_id)
                .order_by(Order.placed_at.desc())
                .limit(args.limit)
            )
            return {
                "orders": [
                    {
                        "order_id": order.id,
                        "restaurant": order.restaurant,
                        "status": order.status,
                        "total_inr": _inr(order.total_micro_inr),
                        "placed_at": order.placed_at.isoformat(),
                    }
                    for order in orders
                ]
            }

    async def get_order(self, args: GetOrder) -> dict[str, Any]:
        async with self._sessions() as session:
            order = await self._own_order(session, args.order_id)
            if order is None:
                return _error(f"order {args.order_id} not found")
            items = await session.scalars(
                select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.position)
            )
            refunded = await _refunded(session, order.id)
        late_minutes = (
            max(0, round((order.delivered_at - order.promised_at).total_seconds() / 60))
            if order.delivered_at
            else None
        )
        return {
            "order_id": order.id,
            "restaurant": order.restaurant,
            "city": order.city,
            "status": order.status,
            "total_inr": _inr(order.total_micro_inr),
            "refunded_inr": _inr(refunded),
            "placed_at": order.placed_at.isoformat(),
            "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
            "minutes_late": late_minutes,
            "items": [
                {
                    "name": item.name,
                    "quantity": item.quantity,
                    "price_inr": _inr(item.price_micro_inr),
                }
                for item in items
            ],
        }

    async def check_refund_eligibility(self, args: CheckRefundEligibility) -> dict[str, Any]:
        async with self._sessions() as session:
            order = await self._own_order(session, args.order_id)
            if order is None:
                return _error(f"order {args.order_id} not found")
            refunded = await _refunded(session, order.id)
        verdict = eligibility(
            status=order.status,
            delivered_at=order.delivered_at,
            total_micro_inr=order.total_micro_inr,
            refunded_micro_inr=refunded,
            reason=args.reason,
            now=self._clock(),
        )
        return {
            "order_id": order.id,
            "eligible": verdict.eligible,
            "reason": verdict.reason,
            "max_refund_inr": _inr(verdict.max_refund_micro_inr),
            "escalation_above_inr": _inr(ESCALATION_ABOVE_MICRO_INR),
        }

    async def issue_refund(self, args: IssueRefund) -> dict[str, Any]:
        amount = inr_to_micro_inr(args.amount_inr)
        try:
            async with self._sessions() as session, session.begin():
                # Locking the order serialises refunds of one order: two at once can never
                # pass the total between them.
                order = await self._own_order(session, args.order_id, lock=True)
                if order is None:
                    return _error(f"order {args.order_id} not found")
                existing = await session.scalar(
                    select(Refund).where(Refund.idempotency_key == args.idempotency_key)
                )
                if existing is not None:
                    if (existing.order_id, existing.amount_micro_inr) != (order.id, amount):
                        return _error("this idempotency_key was already used for another refund")
                    return _refunded_result(existing, already_done=True)
                verdict = eligibility(
                    status=order.status,
                    delivered_at=order.delivered_at,
                    total_micro_inr=order.total_micro_inr,
                    refunded_micro_inr=await _refunded(session, order.id),
                    reason=args.reason,
                    now=self._clock(),
                )
                if not verdict.eligible:
                    return _error(f"not refundable: {verdict.reason}")
                if amount > verdict.max_refund_micro_inr:
                    limit = _inr(verdict.max_refund_micro_inr)
                    return _error(f"at most ₹{limit} can still be refunded on this order")
                if amount > ESCALATION_ABOVE_MICRO_INR:
                    return _error("refunds above ₹1,000 need a person: use escalate_to_human")
                refund = Refund(
                    id=new_id(),
                    order_id=order.id,
                    amount_micro_inr=amount,
                    reason=args.reason,
                    idempotency_key=args.idempotency_key,
                )
                session.add(refund)
        except IntegrityError:
            # The same key, committed meanwhile for another order of this customer.
            return _error("this idempotency_key was already used for another refund")
        return _refunded_result(refund, already_done=False)

    async def escalate_to_human(self, args: EscalateToHuman) -> dict[str, Any]:
        async with self._sessions() as session, session.begin():
            if args.order_id is not None and await self._own_order(session, args.order_id) is None:
                return _error(f"order {args.order_id} not found")
            escalation = Escalation(
                id=new_id(),
                order_id=args.order_id,
                session_id=self._session_id,
                summary=args.summary,
            )
            session.add(escalation)
        return {"ticket_id": str(escalation.id), "status": "a support colleague will reply"}

    async def _own_order(
        self, session: AsyncSession, order_id: str, *, lock: bool = False
    ) -> Order | None:
        query = select(Order).where(Order.id == order_id, Order.customer_id == self._customer_id)
        return await session.scalar(query.with_for_update() if lock else query)


async def _refunded(session: AsyncSession, order_id: str) -> int:
    total = await session.scalar(
        select(func.coalesce(func.sum(Refund.amount_micro_inr), 0)).where(
            Refund.order_id == order_id
        )
    )
    return int(total or 0)


def _refunded_result(refund: Refund, *, already_done: bool) -> dict[str, Any]:
    return {
        "refund_id": str(refund.id),
        "order_id": refund.order_id,
        "amount_inr": _inr(refund.amount_micro_inr),
        "already_done": already_done,
    }
