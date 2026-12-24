"""Input guardrails on a chat request: personal data is redacted before the cache, the provider,
the trace or a log sees it. Blocked topics are in `topics.py`, JSON output in `schema_guard.py`."""

from collections.abc import Mapping
from typing import Any

import orjson
from prometheus_client import Counter

from tomato_common.pii import PiiRedactor, PiiType
from tomato_gateway.schemas import ChatCompletionRequest, ChatMessage, ToolCall

PII_REDACTIONS = Counter(
    "pii_redactions_total",
    "Personal data values found in requests, by team and type.",
    ["team", "type"],
)
TOPIC_BLOCKS = Counter("topic_blocks_total", "Requests refused for a blocked topic.", ["team"])
SCHEMA_CHECKS = Counter(
    "schema_checks_total",
    "JSON answers checked against the requested format, by team and result.",
    ["team", "result"],
)


def redact_request(request: ChatCompletionRequest, redactor: PiiRedactor) -> ChatCompletionRequest:
    """The request with personal data replaced in every free-text field that is forwarded.

    Customer data arrives in user turns, but also in tool results, in earlier assistant turns
    that repeated it, and in OpenAI's `user` and `metadata` fields. Tool definitions are written
    by the team, not its customers, and are left as they are.
    """
    update: dict[str, Any] = {
        "messages": [_redact_message(message, redactor) for message in request.messages]
    }
    extra = request.model_extra or {}
    if isinstance(user := extra.get("user"), str):
        update["user"] = redactor.redact(user)
    if isinstance(metadata := extra.get("metadata"), dict):
        update["metadata"] = {
            key: redactor.redact(value) if isinstance(value, str) else value
            for key, value in metadata.items()
        }
    return request.model_copy(update=update)


def count_pii(team_id: str, counts: Mapping[PiiType, int]) -> None:
    for pii_type, count in counts.items():
        PII_REDACTIONS.labels(team=team_id, type=pii_type).inc(count)


def _redact_message(message: ChatMessage, redactor: PiiRedactor) -> ChatMessage:
    update: dict[str, Any] = {}
    if isinstance(message.content, str):
        update["content"] = redactor.redact(message.content)
    elif message.content:
        update["content"] = [
            {**part, "text": redactor.redact(part["text"])}
            if part.get("type") == "text" and isinstance(part.get("text"), str)
            else part
            for part in message.content
        ]
    if message.tool_calls:
        update["tool_calls"] = [_redact_tool_call(call, redactor) for call in message.tool_calls]
    return message.model_copy(update=update) if update else message


def _redact_tool_call(call: ToolCall, redactor: PiiRedactor) -> ToolCall:
    arguments = _redact_json_text(call.function.arguments, redactor)
    return call.model_copy(
        update={"function": call.function.model_copy(update={"arguments": arguments})}
    )


def _redact_json_text(text: str, redactor: PiiRedactor) -> str:
    """Redact tool-call arguments and keep them valid JSON when they were.

    A phone number can be a JSON number (`{"phone": 9876543210}`); writing the placeholder in
    its place as text would break the JSON, so it becomes a JSON string instead.
    """
    try:
        value = orjson.loads(text)
    except orjson.JSONDecodeError:
        return redactor.redact(text)
    return orjson.dumps(_redact_json_value(value, redactor)).decode()


def _redact_json_value(value: Any, redactor: PiiRedactor) -> Any:
    if isinstance(value, str):
        return redactor.redact(value)
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        as_text = str(value)
        redacted = redactor.redact(as_text)
        return value if redacted == as_text else redacted
    if isinstance(value, dict):
        return {key: _redact_json_value(item, redactor) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_json_value(item, redactor) for item in value]
    return value
