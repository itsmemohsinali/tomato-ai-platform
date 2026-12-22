"""Relaying provider streams to the client, and stopping provider work when the client leaves."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from typing import Any

import structlog
from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from tomato_gateway.accounting import UsageMeter
from tomato_gateway.cache_rules import AnswerRecorder, CachedAnswer, completion_chunks
from tomato_gateway.errors import ClientDisconnectedError, error_body
from tomato_gateway.providers.base import ProviderError
from tomato_gateway.schemas import PROVIDER_USAGE_FIELD, TokenUsage
from tomato_gateway.sse import DONE_EVENT, HEARTBEAT_EVENT, Heartbeat, encode_event

logger = structlog.get_logger(__name__)

StreamEvents = AsyncGenerator[dict[str, Any] | Heartbeat]
STREAM_INTERRUPTED = "stream_interrupted"
SSE_HEADERS: Mapping[str, str] = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


class ProviderStreamResponse(StreamingResponse):
    """Streaming response that always closes its body, so the provider stream stops with it.

    On a client disconnect Starlette abandons the body iterator and leaves closing it to the
    garbage collector, which keeps the provider generating (and billing) for an unknown time.
    Closing it here cancels the provider request as soon as the response ends. With ASGI 2.4
    servers the disconnect is only noticed on the next write; heartbeats bound that delay.
    `on_close` runs after the body is closed, whether or not it was ever iterated.
    """

    def __init__(
        self,
        body: AsyncGenerator[bytes],
        headers: Mapping[str, str],
        on_close: Callable[[], None],
    ) -> None:
        super().__init__(body, media_type="text/event-stream", headers={**headers, **SSE_HEADERS})
        self._body = body
        self._on_close = on_close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                await self._body.aclose()
            finally:
                self._on_close()


async def wait_for_disconnect(request: Request) -> None:
    """Return once the client has gone. The request body must already have been read."""
    while (await request.receive())["type"] != "http.disconnect":
        continue


async def unless_client_leaves[T](request: Request, work: Awaitable[T]) -> T:
    """Await `work`, cancelling it if the client disconnects first."""
    work_task = asyncio.ensure_future(work)
    watcher = asyncio.create_task(wait_for_disconnect(request))
    try:
        await asyncio.wait((work_task, watcher), return_when=asyncio.FIRST_COMPLETED)
    finally:
        watcher.cancel()
        work_task.cancel()
        await asyncio.wait((work_task, watcher))
    if work_task.cancelled():
        logger.info("client_disconnected", phase="waiting_for_provider")
        raise ClientDisconnectedError("The client closed the connection.")
    return work_task.result()


async def first_chunk(
    events: AsyncIterator[dict[str, Any] | Heartbeat],
) -> dict[str, Any] | None:
    """The first real chunk, skipping heartbeats; None when the stream ends without one."""
    async for event in events:
        if not isinstance(event, Heartbeat):
            return event
    return None


async def relay_events(
    first: dict[str, Any],
    events: StreamEvents,
    *,
    meter: UsageMeter,
    include_usage: bool,
    on_provider_error: Callable[[ProviderError], None],
    recorder: AnswerRecorder | None = None,
) -> AsyncGenerator[bytes]:
    """Frame provider chunks as SSE; a provider failure after the first byte becomes an error
    event, because the HTTP status has already been sent. No fallback happens here: content
    from a second provider would be appended to a half-finished answer. Every chunk passes
    through `meter`, so even an unfinished stream can be charged, and through `recorder` when
    the answer may be cached."""
    pending: dict[str, Any] | Heartbeat | None = first
    completed = False
    try:
        try:
            while pending is not None:
                if isinstance(pending, Heartbeat):
                    yield HEARTBEAT_EVENT
                else:
                    _meter_chunk(meter, pending)
                    if recorder is not None:
                        recorder.record_chunk(pending)
                    if (client_chunk := client_visible_chunk(pending, include_usage)) is not None:
                        yield encode_event(client_chunk)
                pending = await anext(events, None)
        except ProviderError as exc:
            logger.warning("stream_interrupted", provider=exc.provider, error=exc.message)
            on_provider_error(exc)
            yield encode_event(
                error_body("The provider stream was interrupted.", "api_error", STREAM_INTERRUPTED)
            )
        yield DONE_EVENT
        completed = True
    finally:
        if not completed:
            logger.info("client_disconnected", phase="streaming")
        await events.aclose()


async def replay_answer(
    answer: CachedAnswer, completion_id: str, created: int, *, include_usage: bool
) -> AsyncGenerator[bytes]:
    """A cached answer as an SSE stream, framed exactly like a live one."""
    async for event in replay_completion(
        answer.to_completion(completion_id, created), include_usage=include_usage
    ):
        yield event


async def replay_completion(
    completion: dict[str, Any], *, include_usage: bool
) -> AsyncGenerator[bytes]:
    """A finished completion (a cached or a schema-checked answer) as an SSE stream."""
    for chunk in completion_chunks(completion, include_usage=include_usage):
        yield encode_event(chunk)
    yield DONE_EVENT


def client_visible_chunk(chunk: dict[str, Any], include_usage: bool) -> dict[str, Any] | None:
    """Usage is always collected for accounting, but only forwarded when the client asked."""
    if include_usage:
        return chunk
    if not chunk.get("choices"):
        return None
    return {key: value for key, value in chunk.items() if key != "usage"}


def _meter_chunk(meter: UsageMeter, chunk: dict[str, Any]) -> None:
    """Record the chunk's text and usage. An adapter may attach the full usage under a private
    field; it is removed here so it never reaches the client."""
    provider_usage: TokenUsage | None = chunk.pop(PROVIDER_USAGE_FIELD, None)
    if provider_usage is None and chunk.get("usage"):
        provider_usage = TokenUsage.from_openai(chunk["usage"])
    meter.record_usage(provider_usage)
    meter.record_chunk(chunk)
