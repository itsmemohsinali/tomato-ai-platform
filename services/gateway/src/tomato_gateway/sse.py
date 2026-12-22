"""Server-Sent Events: parsing provider streams and framing our own."""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass
from typing import Any, Final

import orjson

DONE_EVENT: Final = b"data: [DONE]\n\n"
HEARTBEAT_EVENT: Final = b": ping\n\n"
DONE_MARKER: Final = "[DONE]"
PUMP_BUFFER_SIZE: Final = 64


class Heartbeat:
    """Sentinel yielded by `with_heartbeat` when the source has been idle too long."""


HEARTBEAT: Final = Heartbeat()


@dataclass(frozen=True, slots=True)
class _Item[T]:
    value: T


@dataclass(frozen=True, slots=True)
class _Failed:
    error: Exception


class _Finished:
    pass


def encode_event(payload: dict[str, Any]) -> bytes:
    return b"data: " + orjson.dumps(payload) + b"\n\n"


async def iter_sse_data(lines: AsyncIterator[str]) -> AsyncIterator[str]:
    """Yield the `data` payload of each SSE event; multi-line data is joined with newlines."""
    data_lines: list[str] = []
    async for line in lines:
        if not line:
            if data_lines:
                yield "\n".join(data_lines)
                data_lines = []
            continue
        if line.startswith("data:"):
            data_lines.append(line[5:].removeprefix(" "))
    if data_lines:
        yield "\n".join(data_lines)


async def with_heartbeat[T](
    source: AsyncGenerator[T], interval_s: float, buffer_size: int = PUMP_BUFFER_SIZE
) -> AsyncGenerator[T | Heartbeat]:
    """Re-yield `source`, inserting HEARTBEAT whenever it stays silent for `interval_s`.

    One pump task drives `source` for its whole life, so the provider connection is opened
    and closed in the same task, and a heartbeat timeout never cancels a provider read.
    The bounded queue applies backpressure when the client reads slower than the provider.
    Closing this generator (e.g. client disconnect) cancels the pump, which closes `source`.
    """
    queue: asyncio.Queue[_Item[T] | _Failed | _Finished] = asyncio.Queue(buffer_size)

    async def pump() -> None:
        try:
            # aclosing: when the pump is cancelled while blocked on a full queue, the source
            # is not suspended inside its own frame, so only an explicit aclose() closes it.
            async with contextlib.aclosing(source):
                async for value in source:
                    await queue.put(_Item(value))
        except Exception as exc:
            await queue.put(_Failed(exc))
            return
        await queue.put(_Finished())

    pump_task = asyncio.create_task(pump())
    try:
        while True:
            try:
                message = await asyncio.wait_for(queue.get(), interval_s)
            except TimeoutError:
                yield HEARTBEAT
                continue
            if isinstance(message, _Failed):
                raise message.error
            if isinstance(message, _Finished):
                return
            yield message.value
    finally:
        pump_task.cancel()
        # wait() lets the pump finish without re-raising its CancelledError, so a cancellation
        # of this task itself still propagates instead of being swallowed.
        await asyncio.wait((pump_task,))
