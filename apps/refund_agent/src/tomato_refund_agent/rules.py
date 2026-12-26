"""Refund rules. They live here in code, not in the prompt: the model can be wrong or tricked,
the money rules cannot."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from tomato_common.money import MICRO_INR_PER_INR

REFUND_WINDOW = timedelta(hours=48)
# Larger refunds need a person: the agent may only escalate them.
ESCALATION_ABOVE_MICRO_INR = 1_000 * MICRO_INR_PER_INR


class ReasonCategory(StrEnum):
    LATE_DELIVERY = "late_delivery"
    MISSING_ITEM = "missing_item"
    WRONG_ITEM = "wrong_item"
    QUALITY_ISSUE = "quality_issue"


@dataclass(frozen=True, slots=True)
class Eligibility:
    eligible: bool
    # Why not, in words the agent can pass on; empty when eligible.
    reason: str
    max_refund_micro_inr: int


def eligibility(
    *,
    status: str,
    delivered_at: datetime | None,
    total_micro_inr: int,
    refunded_micro_inr: int,
    reason: str,
    now: datetime,
) -> Eligibility:
    left = max(total_micro_inr - refunded_micro_inr, 0)
    if reason not in set(ReasonCategory):
        allowed = ", ".join(ReasonCategory)
        return Eligibility(False, f"the reason must be one of: {allowed}", 0)
    if status != "delivered" or delivered_at is None:
        return Eligibility(False, "the order has not been delivered", 0)
    if now - delivered_at > REFUND_WINDOW:
        return Eligibility(False, "refunds are only possible within 48 hours of delivery", 0)
    if left == 0:
        return Eligibility(False, "the order has already been refunded in full", 0)
    return Eligibility(True, "", left)
