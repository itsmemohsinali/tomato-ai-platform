"""At-least-once stream processing: acknowledge after success, reclaim, dead-letter, retry."""

import asyncio
import random
from collections.abc import Mapping, Sequence

import pytest
from redis.asyncio import Redis

from tomato_common.streams import (
    ConsumerOptions,
    StoreUnavailableError,
    StreamConsumer,
    StreamMessage,
)

pytestmark = pytest.mark.integration

STREAM = "stream:test"
DEAD_LETTERS = "stream:test:dlq"
GROUP = "testers"
FAST = ConsumerOptions(
    block_ms=10, claim_idle_ms=0, retry_backoff_base_s=0.001, retry_backoff_cap_s=0.002
)


class RecordingConsumer(StreamConsumer):
    """Records each batch it is given; the payloads decide what happens to them.

    `poison` is rejected as unprocessable and `crash` makes the whole batch fail.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        consumer: str = "worker-1",
        options: ConsumerOptions = FAST,
        unavailable_times: int = 0,
    ) -> None:
        super().__init__(
            redis,
            stream=STREAM,
            group=GROUP,
            consumer=consumer,
            dead_letter_stream=DEAD_LETTERS,
            options=options,
            rng=random.Random(0),
        )
        self.batches: list[list[bytes]] = []
        self._unavailable_times = unavailable_times

    async def handle_batch(self, messages: Sequence[StreamMessage]) -> Mapping[str, str]:
        payloads = [message.fields[b"n"] for message in messages]
        self.batches.append(payloads)
        if self._unavailable_times:
            self._unavailable_times -= 1
            raise StoreUnavailableError("store is down")
        if b"crash" in payloads:
            raise RuntimeError("handler bug")
        return {message.id: "poison" for message in messages if message.fields[b"n"] == b"poison"}


async def _add(redis: Redis, *payloads: str) -> list[str]:
    return [(await redis.xadd(STREAM, {"n": payload})).decode() for payload in payloads]


async def _pending(redis: Redis) -> int:
    summary = await redis.xpending(STREAM, GROUP)
    return int(summary["pending"])


async def _dead_letters(redis: Redis) -> list[dict[bytes, bytes]]:
    return [fields for _, fields in await redis.xrange(DEAD_LETTERS)]


@pytest.fixture
async def consumer(redis: Redis) -> RecordingConsumer:
    recording = RecordingConsumer(redis)
    await recording.create_group()
    return recording


async def test_batch_is_handled_in_one_call_then_acknowledged(
    consumer: RecordingConsumer, redis: Redis
) -> None:
    await _add(redis, "a", "b", "c")

    handled = await consumer.process_next_batch()

    assert handled == 3
    assert consumer.batches == [[b"a", b"b", b"c"]]
    assert await _pending(redis) == 0
    assert await consumer.process_next_batch() == 0


async def test_batch_holds_at_most_batch_size_messages(redis: Redis) -> None:
    consumer = RecordingConsumer(redis, options=FAST.model_copy(update={"batch_size": 2}))
    await consumer.create_group()
    await _add(redis, "a", "b", "c")

    await consumer.process_next_batch()
    await consumer.process_next_batch()

    assert consumer.batches == [[b"a", b"b"], [b"c"]]


async def test_unprocessable_message_is_dead_lettered_at_once_and_the_rest_acknowledged(
    consumer: RecordingConsumer, redis: Redis
) -> None:
    ids = await _add(redis, "a", "poison", "c")

    await consumer.process_next_batch()

    assert await _dead_letters(redis) == [
        {b"n": b"poison", b"source_id": ids[1].encode(), b"reason": b"poison"}
    ]
    assert await _pending(redis) == 0
    assert consumer.batches == [[b"a", b"poison", b"c"]]


async def test_failing_batch_is_redelivered_then_dead_lettered_after_max_deliveries(
    consumer: RecordingConsumer, redis: Redis
) -> None:
    await _add(redis, "crash")

    for _ in range(FAST.max_deliveries + 2):
        await consumer.process_next_batch()

    assert len(consumer.batches) == FAST.max_deliveries == 5
    [dead] = await _dead_letters(redis)
    assert dead[b"n"] == b"crash"
    assert dead[b"reason"] == b"not processed after 5 deliveries"
    assert await _pending(redis) == 0


async def test_store_outage_is_retried_in_place_and_never_dead_letters(redis: Redis) -> None:
    # One delivery allowed: a redelivery per retry would dead-letter the batch at once.
    options = FAST.model_copy(update={"max_deliveries": 1})
    consumer = RecordingConsumer(redis, options=options, unavailable_times=3)
    await consumer.create_group()
    await _add(redis, "a", "b")

    await consumer.process_next_batch()

    assert consumer.batches == [[b"a", b"b"]] * 4
    assert await _dead_letters(redis) == []
    assert await _pending(redis) == 0


async def test_stop_during_store_outage_leaves_the_batch_pending(redis: Redis) -> None:
    options = FAST.model_copy(update={"retry_backoff_base_s": 0.05, "retry_backoff_cap_s": 0.05})
    consumer = RecordingConsumer(redis, options=options, unavailable_times=1_000_000)
    await consumer.create_group()
    await _add(redis, "a", "b")

    processing = asyncio.create_task(consumer.process_next_batch())
    await asyncio.sleep(0.1)
    consumer.stop()

    assert await asyncio.wait_for(processing, timeout=1) == 2
    assert await _pending(redis) == 2
    assert await _dead_letters(redis) == []


async def test_messages_of_a_dead_worker_are_claimed_once_idle(redis: Redis) -> None:
    survivor = RecordingConsumer(
        redis, consumer="survivor", options=FAST.model_copy(update={"claim_idle_ms": 200})
    )
    await survivor.create_group()
    await _add(redis, "a", "b")
    # Another worker reads the batch and dies before acknowledging it.
    await redis.xreadgroup(GROUP, "dead-worker", {STREAM: ">"})

    assert await survivor.process_next_batch() == 0
    await asyncio.sleep(0.25)
    assert await survivor.process_next_batch() == 2

    assert survivor.batches == [[b"a", b"b"]]
    assert await _pending(redis) == 0
    assert await survivor.process_next_batch() == 0


async def test_new_group_starts_at_the_oldest_entry_and_creating_it_twice_is_harmless(
    redis: Redis,
) -> None:
    await _add(redis, "written-before-any-worker")
    consumer = RecordingConsumer(redis)

    await consumer.create_group()
    await consumer.create_group()
    await consumer.process_next_batch()

    assert consumer.batches == [[b"written-before-any-worker"]]


async def test_run_returns_after_stop(redis: Redis) -> None:
    consumer = RecordingConsumer(redis)
    running = asyncio.create_task(consumer.run())
    await _add(redis, "a")
    await asyncio.sleep(0.05)

    consumer.stop()

    await asyncio.wait_for(running, timeout=1)
    assert consumer.batches == [[b"a"]]
