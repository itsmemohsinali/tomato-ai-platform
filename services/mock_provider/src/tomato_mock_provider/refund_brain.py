"""A deterministic stand-in for a model deciding refund requests.

It reads the order facts from the rendered request and applies only the rules that the system
prompt states, so a prompt that spells out more of the policy scores higher because of its
text. It says nothing about how a real model would do (OPEN_QUESTIONS item 8).
"""

import re

import orjson

# The facts line of the `refund-decision` prompt's user message, once rendered.
_FACTS = re.compile(
    r"total ₹(?P<total>\d+), delivered (?P<hours>\d+) hours ago, "
    r"already refunded ₹(?P<refunded>\d+)\. The customer asks for ₹(?P<asked>\d+)"
)
WINDOW_RULE = "48 hours"
ESCALATION_RULE = "₹1,000"
WINDOW_HOURS = 48
ESCALATION_LIMIT_INR = 1_000


def refund_decision(system_text: str, user_text: str) -> str | None:
    """The JSON answer, or None when the request is not a refund decision."""
    facts = _FACTS.search(user_text)
    if facts is None:
        return None
    total, hours = int(facts["total"]), int(facts["hours"])
    refunded, asked = int(facts["refunded"]), int(facts["asked"])
    amount = min(asked, max(total - refunded, 0))
    if amount == 0:
        decision = "deny"
    elif WINDOW_RULE in system_text and hours > WINDOW_HOURS:
        decision, amount = "deny", 0
    elif ESCALATION_RULE in system_text and amount > ESCALATION_LIMIT_INR:
        decision = "escalate"
    else:
        decision = "approve"
    return orjson.dumps({"decision": decision, "amount_inr": amount}).decode()
