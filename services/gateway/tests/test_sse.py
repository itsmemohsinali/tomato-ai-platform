import asyncio
from collections.abc import AsyncIterator

import pytest

from tomato_gateway.sse import HEARTBEAT, encode_event, iter_sse_data, with_heartbeat


async def _lines(*lines: str) -> AsyncIterator[str]:
    for line in lines:
        yield line


async def test_iter_sse_data_yields_one_payload_per_event() -> None:
    events = iter_sse_data(
        _lines("event: delta", 'data: {"a": 1}', "", ": comment", "data:[DONE]", "")
    )

    assert [data async for data in events] == ['{"a": 1}', "[DONE]"]


async def test_iter_sse_data_joins_multiline_data_and_flushes_last_event() -> None:
    events = iter_sse_data(_lines("data: first", "data: second"))

    assert [data async for data in events] == ["first\nsecond"]


def test_encode_event_frames_json_as_sse() -> None:
    assert encode_event({"a": "é"}) == b'data: {"a":"\xc3\xa9"}\n\n'


async def test_heartbeat_is_inserted_while_source_is_silent() -> None:
    async def slow_source() -> AsyncIterator[int]:
        yield 1
        await asyncio.sleep(0.05)
        yield 2

    items = [item async for item in with_heartbeat(slow_source(), interval_s=0.01)]

    assert [item for item in items if item is not HEARTBEAT] == [1, 2]
    assert HEARTBEAT in items


async def test_source_error_is_re_raised_after_earlier_items() -> None:
    async def failing_source() -> AsyncIterator[int]:
        yield 1
        raise ValueError("provider broke")

    stream = with_heartbeat(failing_source(), interval_s=1)

    assert await anext(stream) == 1
    with pytest.raises(ValueError, match="provider broke"):
        await anext(stream)


async def test_closing_the_stream_cancels_and_closes_the_source() -> None:
    source_closed = asyncio.Event()

    async def endless_source() -> AsyncIterator[int]:
        try:
            while True:
                yield 1
                await asyncio.sleep(0.01)
        finally:
            source_closed.set()

    stream = with_heartbeat(endless_source(), interval_s=1)
    assert await anext(stream) == 1
    await stream.aclose()

    await asyncio.wait_for(source_closed.wait(), timeout=1)
