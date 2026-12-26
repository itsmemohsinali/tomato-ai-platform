"""Demo data: about 20 customers and 60 orders, with the tricky refund cases on two customers.

Times are relative to when the seed runs, so the 48-hour window cases stay true on a re-seed.
Running it again refreshes customers, orders and items in place, keeps refunds made in demos,
and adds the seeded refunds only once (fixed idempotency keys).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tomato_common.ids import new_id
from tomato_common.money import MICRO_INR_PER_INR
from tomato_refund_agent.models import Customer, Order, OrderItem, Refund

CITIES = ("Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune", "Kolkata", "Jaipur")
RESTAURANTS = (
    ("Meghana Foods", (("Chicken biryani", 340), ("Gobi manchurian", 180))),
    ("Paradise Biryani", (("Mutton biryani", 420), ("Double ka meetha", 120))),
    ("Saravana Bhavan", (("Masala dosa", 140), ("Filter coffee", 60))),
    ("Karim's", (("Mutton korma", 380), ("Roomali roti", 30))),
    ("MTR", (("Rava idli", 110), ("Bisi bele bath", 150))),
    ("Haldiram's", (("Chole bhature", 220), ("Rasmalai", 140))),
    ("Bademiya", (("Seekh kebab", 260), ("Baida roti", 180))),
    ("Peter Cat", (("Chelo kebab", 520), ("Iced tea", 120))),
)
NAMES = (
    "Asha Iyer", "Rohan Mehta", "Priya Nair", "Arjun Reddy", "Kavya Sharma", "Vikram Singh",
    "Ananya Das", "Rahul Gupta", "Meera Pillai", "Siddharth Rao", "Neha Joshi", "Aditya Kulkarni",
    "Ishita Banerjee", "Karan Malhotra", "Divya Menon", "Farhan Qureshi", "Sneha Patil",
    "Manish Agarwal", "Lakshmi Krishnan", "Imran Sheikh",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class SeedOrder:
    id: str
    customer: str
    restaurant: int
    quantities: tuple[int, int]
    hours_since_delivery: float | None
    minutes_late: int = 0
    status: str = "delivered"
    refunded_inr: int = 0


# The demo cases: each is one path of the agent.
TRICKY = (
    SeedOrder("TMT-2001", "CUST-01", 0, (1, 1), 3, minutes_late=75),  # late: approve
    SeedOrder("TMT-2002", "CUST-01", 1, (1, 1), 60),  # window expired: deny
    SeedOrder("TMT-2003", "CUST-01", 7, (4, 3), 5),  # ₹2,440: escalate
    SeedOrder("TMT-2004", "CUST-02", 3, (1, 2), 4, refunded_inr=440),  # already refunded: deny
    SeedOrder("TMT-2005", "CUST-02", 5, (2, 1), 6, refunded_inr=300),  # partly refunded
    SeedOrder("TMT-2006", "CUST-02", 2, (2, 1), 2),  # missing item: approve
    SeedOrder("TMT-2007", "CUST-02", 6, (1, 1), None, status="out_for_delivery"),
)


def demo_orders() -> list[SeedOrder]:
    """The tricky cases, then three ordinary orders for every other customer."""
    orders = list(TRICKY)
    number = 2100
    for index in range(2, len(NAMES)):
        for slot in range(3):
            number += 1
            orders.append(
                SeedOrder(
                    f"TMT-{number}",
                    _customer_id(index),
                    (index + slot) % len(RESTAURANTS),
                    (1 + slot % 2, 1),
                    hours_since_delivery=12 + 30 * slot + index,
                    minutes_late=(index * 7) % 50,
                )
            )
    return orders


def _customer_id(index: int) -> str:
    return f"CUST-{index + 1:02d}"


def _micro(rupees: int) -> int:
    return rupees * MICRO_INR_PER_INR


async def seed(sessions: async_sessionmaker[AsyncSession], now: datetime | None = None) -> int:
    """Load or refresh the demo data; returns the number of orders."""
    now = now or datetime.now(UTC)
    orders = demo_orders()
    customers = [
        {"id": _customer_id(i), "name": name, "city": CITIES[i % len(CITIES)]}
        for i, name in enumerate(NAMES)
    ]
    order_rows, item_rows, refund_rows = [], [], []
    for order in orders:
        restaurant, menu = RESTAURANTS[order.restaurant]
        city = CITIES[(int(order.customer[-2:]) - 1) % len(CITIES)]
        total = sum(price * qty for (_, price), qty in zip(menu, order.quantities, strict=True))
        delivered = (
            now - timedelta(hours=order.hours_since_delivery)
            if order.hours_since_delivery is not None
            else None
        )
        promised = (delivered or now) - timedelta(minutes=order.minutes_late)
        order_rows.append(
            {
                "id": order.id,
                "customer_id": order.customer,
                "restaurant": restaurant,
                "city": city,
                "status": order.status,
                "total_micro_inr": _micro(total),
                "placed_at": promised - timedelta(minutes=40),
                "promised_at": promised,
                "delivered_at": delivered,
            }
        )
        item_rows += [
            {
                "order_id": order.id,
                "position": position,
                "name": name,
                "quantity": qty,
                "price_micro_inr": _micro(price),
            }
            for position, ((name, price), qty) in enumerate(
                zip(menu, order.quantities, strict=True), start=1
            )
        ]
        if order.refunded_inr:
            refund_rows.append(
                {
                    "id": new_id(),
                    "order_id": order.id,
                    "amount_micro_inr": _micro(order.refunded_inr),
                    "reason": "missing_item",
                    "idempotency_key": f"seed-{order.id}",
                }
            )
    async with sessions() as session, session.begin():
        await _upsert(session, Customer, customers, ["id"])
        await _upsert(session, Order, order_rows, ["id"])
        await _upsert(session, OrderItem, item_rows, ["order_id", "position"])
        await session.execute(insert(Refund).on_conflict_do_nothing(), refund_rows)
    return len(orders)


async def _upsert(
    session: AsyncSession, model: type, rows: Sequence[Mapping[str, object]], keys: list[str]
) -> None:
    statement = insert(model)
    updates = {column: statement.excluded[column] for column in rows[0] if column not in keys}
    await session.execute(statement.on_conflict_do_update(index_elements=keys, set_=updates), rows)
