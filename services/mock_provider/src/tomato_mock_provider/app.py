"""Fake LLM providers for local runs and end-to-end tests. Never part of a production image.

A path prefix names the provider: `POST /<provider>/v1/chat/completions` speaks the OpenAI wire
format and `POST /<provider>/v1/messages` the Anthropic one, so one process can stand in for
every provider in the catalog. Failures are programmed per provider with `POST /_program`;
`GET /_calls` reports how many calls each provider received; `DELETE /_program` resets both.

The answer text is chosen from the request itself, so it needs no state between calls:
- `[mock:echo]` in a user message: the last user message is repeated back.
- `[mock:words=200]`: an answer of that many words, streamed at the speed of a real model.
- a request for JSON gets `{"answer": "Hello from <provider>."}`, unless a user message holds
  `[mock:json-bad-once]` (broken JSON, then a good answer to the repair call, recognised by the
  broken answer in its history) or `[mock:json-bad-always]` (broken JSON every time).
- a JSON request whose user message holds the order facts of the `refund-decision` prompt gets
  a decision from the refund brain (`refund_brain.py`).
"""

import asyncio
import re
import uuid
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import orjson
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from tomato_mock_provider.agent_brain import (
    ToolCall,
    anthropic_tool_names,
    is_agent_request,
    next_step,
    openai_tool_names,
)
from tomato_mock_provider.refund_brain import refund_decision

HANG_S = 3_600
WORDS = ("Hello", " from", " {provider}", ".")
USAGE = {"prompt_tokens": 11, "completion_tokens": 4}
ECHO_MARKER = "[mock:echo]"
WORDS_MARKER = re.compile(r"\[mock:words=(\d{1,4})\]")
WORD_PAUSE_S = 0.025  # about 40 words a second
JSON_BAD_ONCE_MARKER = "[mock:json-bad-once]"
JSON_BAD_ALWAYS_MARKER = "[mock:json-bad-always]"
# Not JSON at all, so it fails both a JSON schema and a plain JSON-object check.
BROKEN_JSON = '{"answer": "Hello'


class Mode(StrEnum):
    OK = "ok"
    STATUS = "status"  # value: HTTP status code
    RATE_LIMITED = "rate_limited"  # value: Retry-After seconds
    HANG = "hang"
    SLOW_FIRST_CHUNK = "slow_first_chunk"  # value: delay in ms
    DIE_MID_STREAM = "die_mid_stream"


@dataclass(frozen=True, slots=True)
class Behaviour:
    mode: Mode = Mode.OK
    value: float = 0


class ProviderStreamAbortedError(Exception):
    """Raised inside a response body so the server drops the connection mid-stream."""


class Program:
    """Per-provider queue of programmed behaviours; `times=None` sets the lasting default."""

    def __init__(self) -> None:
        self._queued: dict[str, deque[Behaviour]] = {}
        self._defaults: dict[str, Behaviour] = {}
        self.calls: Counter[str] = Counter()

    def set(self, provider: str, behaviour: Behaviour, times: int | None) -> None:
        if times is None:
            self._defaults[provider] = behaviour
            self._queued.pop(provider, None)
        else:
            self._queued.setdefault(provider, deque()).extend([behaviour] * times)

    def next_for(self, provider: str) -> Behaviour:
        self.calls[provider] += 1
        queued = self._queued.get(provider)
        if queued:
            return queued.popleft()
        return self._defaults.get(provider, Behaviour())

    def reset(self) -> None:
        self._queued.clear()
        self._defaults.clear()
        self.calls.clear()


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "") for part in content or [] if isinstance(part, dict))


def _system_text(body: dict[str, Any]) -> str:
    """System instructions in either wire format: Anthropic's `system`, OpenAI's messages."""
    system = body.get("system") or ""
    parts = [system if isinstance(system, str) else _message_text({"content": system})]
    parts += [
        _message_text(m)
        for m in body.get("messages") or []
        if m.get("role") in {"system", "developer"}
    ]
    return "\n".join(parts)


def _wants_json(body: dict[str, Any]) -> bool:
    if (body.get("response_format") or {}).get("type") in {"json_object", "json_schema"}:
        return True
    # The Anthropic adapter asks for JSON in the system prompt.
    return "Reply with only a JSON" in _system_text(body)


def _text(provider: str, body: dict[str, Any] | None = None) -> list[str]:
    """The answer in the pieces a stream sends."""
    messages = (body or {}).get("messages") or []
    user_texts = [_message_text(m) for m in messages if m.get("role") == "user"]
    if user_texts and ECHO_MARKER in user_texts[-1]:
        return [user_texts[-1]]
    if user_texts and (long_answer := WORDS_MARKER.search(user_texts[-1])):
        return ["word "] * int(long_answer[1])
    if body is not None and _wants_json(body):
        repairing = any(
            m.get("role") == "assistant" and _message_text(m) == BROKEN_JSON for m in messages
        )
        if any(JSON_BAD_ALWAYS_MARKER in text for text in user_texts) or (
            not repairing and any(JSON_BAD_ONCE_MARKER in text for text in user_texts)
        ):
            return [BROKEN_JSON]
        if user_texts and (decision := refund_decision(_system_text(body), user_texts[-1])):
            return [decision]
        return ['{"answer": ', orjson.dumps(f"Hello from {provider}.").decode(), "}"]
    return [word.format(provider=provider) for word in WORDS]


def _failure(behaviour: Behaviour) -> Response | None:
    if behaviour.mode is Mode.STATUS:
        status = int(behaviour.value)
        return JSONResponse({"error": {"message": f"mock {status}"}}, status_code=status)
    if behaviour.mode is Mode.RATE_LIMITED:
        return JSONResponse(
            {"error": {"message": "mock rate limit"}},
            status_code=429,
            headers={"Retry-After": str(int(behaviour.value))},
        )
    return None


async def _delay_first_byte(behaviour: Behaviour) -> None:
    if behaviour.mode is Mode.HANG:
        await asyncio.sleep(HANG_S)
    elif behaviour.mode is Mode.SLOW_FIRST_CHUNK:
        await asyncio.sleep(behaviour.value / 1000)


def _sse(
    events: Callable[[], AsyncIterator[bytes]], behaviour: Behaviour, pause_s: float
) -> StreamingResponse:
    async def body() -> AsyncIterator[bytes]:
        await _delay_first_byte(behaviour)
        sent = 0
        async for event in events():
            yield event
            sent += 1
            await asyncio.sleep(pause_s)
            if behaviour.mode is Mode.DIE_MID_STREAM and sent == 2:
                raise ProviderStreamAbortedError("programmed mid-stream failure")

    return StreamingResponse(body(), media_type="text/event-stream")


def _openai_event(payload: dict[str, Any]) -> bytes:
    return b"data: " + orjson.dumps(payload) + b"\n\n"


def _agent_step(body: dict[str, Any], tool_names: list[str]) -> ToolCall | str | None:
    """The scripted refund-agent step, when the request carries the agent's tools."""
    return next_step(body) if is_agent_request(tool_names) else None


def _call_id(prefix: str) -> str:
    # Ids must differ across one conversation, or tool results pair with the wrong call.
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _openai_tool_call(body: dict[str, Any], step: ToolCall | str | None) -> dict[str, Any] | None:
    tools = body.get("tools") or []
    if isinstance(step, str) or not tools:
        return None
    name, arguments = (
        (step.name, orjson.dumps(step.arguments).decode())
        if step
        else (tools[0]["function"]["name"], "{}")
    )
    return {
        "id": _call_id("call") if step else "call_mock",
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


async def list_models(request: Request) -> Response:
    """What the gateway's provider check calls; it is not counted or programmed as a chat call."""
    return JSONResponse({"object": "list", "data": []})


async def openai_chat(request: Request) -> Response:
    provider = request.path_params["provider"]
    behaviour = PROGRAM.next_for(provider)
    if failure := _failure(behaviour):
        return failure
    body = orjson.loads(await request.body())
    step = _agent_step(body, openai_tool_names(body))
    tool_call = _openai_tool_call(body, step)
    words = [step] if isinstance(step, str) else _text(provider, body)
    base = {"id": "chatcmpl-mock", "created": 1, "model": body["model"]}

    if not body.get("stream"):
        await _delay_first_byte(behaviour)
        message: dict[str, Any] = (
            {"role": "assistant", "content": None, "tool_calls": [tool_call]}
            if tool_call
            else {"role": "assistant", "content": "".join(words)}
        )
        return JSONResponse(
            {
                **base,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if tool_call else "stop",
                    }
                ],
                "usage": {**USAGE, "total_tokens": sum(USAGE.values())},
            }
        )

    def chunk(delta: dict[str, Any], finish: str | None = None) -> bytes:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        return _openai_event({**base, "object": "chat.completion.chunk", "choices": [choice]})

    async def events() -> AsyncIterator[bytes]:
        yield chunk({"role": "assistant", "content": ""})
        if tool_call:
            yield chunk({"tool_calls": [{"index": 0, **tool_call}]})
            yield chunk({}, "tool_calls")
        else:
            for word in words:
                yield chunk({"content": word})
            yield chunk({}, "stop")
        if (body.get("stream_options") or {}).get("include_usage"):
            usage_chunk = {**base, "object": "chat.completion.chunk", "choices": []}
            yield _openai_event({**usage_chunk, "usage": USAGE})
        yield b"data: [DONE]\n\n"

    return _sse(events, behaviour, WORD_PAUSE_S if len(words) > len(WORDS) else 0)


def _anthropic_event(payload: dict[str, Any]) -> bytes:
    return f"event: {payload['type']}\n".encode() + b"data: " + orjson.dumps(payload) + b"\n\n"


async def anthropic_messages(request: Request) -> Response:
    provider = request.path_params["provider"]
    behaviour = PROGRAM.next_for(provider)
    if failure := _failure(behaviour):
        return failure
    body = orjson.loads(await request.body())
    tools = body.get("tools") or []
    usage = {"input_tokens": USAGE["prompt_tokens"], "output_tokens": USAGE["completion_tokens"]}
    step = _agent_step(body, anthropic_tool_names(body))
    words = [step] if isinstance(step, str) else _text(provider, body)
    tool_block: dict[str, Any] | None = None
    if isinstance(step, ToolCall):
        tool_block = {"type": "tool_use", "id": _call_id("toolu"), "name": step.name, "input": {}}
    elif tools and step is None:
        tool_block = {"type": "tool_use", "id": "toolu_mock", "name": tools[0]["name"], "input": {}}
    tool_input = step.arguments if isinstance(step, ToolCall) else {}

    if not body.get("stream"):
        await _delay_first_byte(behaviour)
        content = (
            [{**tool_block, "input": tool_input}]
            if tool_block
            else [{"type": "text", "text": "".join(words)}]
        )
        return JSONResponse(
            {
                "id": "msg_mock",
                "type": "message",
                "role": "assistant",
                "model": body["model"],
                "content": content,
                "stop_reason": "tool_use" if tool_block else "end_turn",
                "usage": usage,
            }
        )

    async def events() -> AsyncIterator[bytes]:
        message = {"id": "msg_mock", "model": body["model"], "usage": {"input_tokens": 11}}
        yield _anthropic_event({"type": "message_start", "message": message})
        if tool_block:
            yield _anthropic_event(
                {"type": "content_block_start", "index": 0, "content_block": tool_block}
            )
            delta = {"type": "input_json_delta", "partial_json": orjson.dumps(tool_input).decode()}
            yield _anthropic_event({"type": "content_block_delta", "index": 0, "delta": delta})
        else:
            start = {"type": "text", "text": ""}
            yield _anthropic_event(
                {"type": "content_block_start", "index": 0, "content_block": start}
            )
            for word in words:
                delta = {"type": "text_delta", "text": word}
                yield _anthropic_event({"type": "content_block_delta", "index": 0, "delta": delta})
        yield _anthropic_event({"type": "content_block_stop", "index": 0})
        stop_reason = "tool_use" if tool_block else "end_turn"
        yield _anthropic_event(
            {
                "type": "message_delta",
                "delta": {"stop_reason": stop_reason},
                "usage": {"output_tokens": usage["output_tokens"]},
            }
        )
        yield _anthropic_event({"type": "message_stop"})

    return _sse(events, behaviour, WORD_PAUSE_S if len(words) > len(WORDS) else 0)


async def program(request: Request) -> Response:
    if request.method == "DELETE":
        PROGRAM.reset()
        return Response(status_code=204)
    payload = orjson.loads(await request.body())
    behaviour = Behaviour(Mode(payload.get("mode", Mode.OK)), float(payload.get("value", 0)))
    PROGRAM.set(payload["provider"], behaviour, payload.get("times"))
    return Response(status_code=204)


async def calls(_: Request) -> Response:
    return JSONResponse(dict(PROGRAM.calls))


PROGRAM = Program()
app = Starlette(
    routes=[
        Route("/{provider}/v1/chat/completions", openai_chat, methods=["POST"]),
        Route("/{provider}/v1/messages", anthropic_messages, methods=["POST"]),
        Route("/{provider}/v1/models", list_models, methods=["GET"]),
        Route("/_program", program, methods=["POST", "DELETE"]),
        Route("/_calls", calls, methods=["GET"]),
    ]
)
