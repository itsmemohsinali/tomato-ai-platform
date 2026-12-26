"""A scripted stand-in for a model driving the refund agent's tools.

It reads the conversation in either wire format and picks the next step from the tool results of
the current turn, so the agent's loop, tools and gateway path can be tested end to end without a
real model. It says nothing about how a real model would do (OPEN_QUESTIONS item 8).
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import orjson

AGENT_TOOLS = frozenset(
    {"get_order", "check_refund_eligibility", "issue_refund", "escalate_to_human"}
)
_ORDER_ID = re.compile(r"\bTMT-\d+\b")
_RUPEES = re.compile(r"₹\s?(\d+(?:\.\d{1,2})?)")
_CATEGORIES = (
    ("late_delivery", ("late", "delay", "took ages", "cold")),
    ("missing_item", ("missing", "didn't get", "did not get", "not in the bag")),
    ("wrong_item", ("wrong", "different", "not what i ordered")),
)


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class _Turn:
    user_text: str = ""
    # (tool name, arguments, result) of the calls made since the user's last message.
    steps: list[tuple[str, dict[str, Any], dict[str, Any]]] = field(default_factory=list)


def is_agent_request(tool_names: list[str]) -> bool:
    return AGENT_TOOLS.issubset(tool_names)


def openai_tool_names(body: dict[str, Any]) -> list[str]:
    return [t.get("function", {}).get("name", "") for t in body.get("tools") or []]


def anthropic_tool_names(body: dict[str, Any]) -> list[str]:
    return [t.get("name", "") for t in body.get("tools") or []]


def next_step(body: dict[str, Any]) -> ToolCall | str:
    """The next tool call, or the final reply text, for an OpenAI or Anthropic request body."""
    turn = _current_turn(body.get("messages") or [])
    if not turn.steps:
        order_id = _ORDER_ID.search(turn.user_text)
        if order_id is None:
            return "Could you share your order id? It looks like TMT-1234."
        return ToolCall("get_order", {"order_id": order_id.group()})
    name, arguments, result = turn.steps[-1]
    if "error" in result:
        return f"Sorry, I could not do that: {result['error']}."
    if name == "get_order":
        return ToolCall(
            "check_refund_eligibility",
            {"order_id": result["order_id"], "reason": _category(turn.user_text)},
        )
    if name == "check_refund_eligibility":
        return _decide(turn.user_text, arguments, result)
    if name == "issue_refund":
        return (
            f"Done: ₹{result['amount_inr']} has been refunded for order {result['order_id']}. "
            "It should reach you in 3 to 5 days."
        )
    return "I have passed this to a support colleague, who will get back to you shortly."


def _decide(user_text: str, arguments: dict[str, Any], verdict: dict[str, Any]) -> ToolCall | str:
    order_id = verdict["order_id"]
    if not verdict["eligible"]:
        return f"I'm sorry, order {order_id} can't be refunded: {verdict['reason']}."
    most = Decimal(str(verdict["max_refund_inr"]))
    asked = _RUPEES.search(user_text)
    amount = min(Decimal(asked.group(1)), most) if asked else most
    if amount > Decimal(str(verdict["escalation_above_inr"])):
        return ToolCall(
            "escalate_to_human",
            {
                "order_id": order_id,
                "summary": f"Customer asks for a ₹{amount} refund on {order_id}; above the limit.",
            },
        )
    return ToolCall(
        "issue_refund",
        {
            "order_id": order_id,
            "amount_inr": str(amount),
            "reason": arguments["reason"],
            "idempotency_key": f"{order_id}-{arguments['reason']}",
        },
    )


def _category(text: str) -> str:
    lowered = text.lower()
    for category, words in _CATEGORIES:
        if any(word in lowered for word in words):
            return category
    return "quality_issue"


def _current_turn(messages: list[dict[str, Any]]) -> _Turn:
    turn = _Turn()
    # Tool call id -> (name, arguments), in both formats.
    calls: dict[str, tuple[str, dict[str, Any]]] = {}
    for message in messages:
        role, content = message.get("role"), message.get("content")
        if role == "assistant":
            for call in message.get("tool_calls") or []:
                calls[call["id"]] = (
                    call["function"]["name"],
                    _loads(call["function"]["arguments"]),
                )
            for block in content if isinstance(content, list) else []:
                if block.get("type") == "tool_use":
                    calls[block["id"]] = (block["name"], block.get("input") or {})
        elif role == "tool":
            name, arguments = calls.get(message.get("tool_call_id", ""), ("", {}))
            turn.steps.append((name, arguments, _loads(_text(content))))
        elif role == "user":
            if isinstance(content, str):
                turn = _Turn(user_text=content)
                continue
            results = [b for b in content or [] if b.get("type") == "tool_result"]
            if not results:
                turn = _Turn(user_text=_text(content))
            for block in results:
                name, arguments = calls.get(block.get("tool_use_id", ""), ("", {}))
                turn.steps.append((name, arguments, _loads(_text(block.get("content")))))
    return turn


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content or [] if isinstance(b, dict))


def _loads(raw: str) -> dict[str, Any]:
    try:
        value = orjson.loads(raw or "{}")
    except orjson.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}
