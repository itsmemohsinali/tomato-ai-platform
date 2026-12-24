"""Consumer-group reading shared by every stream worker: read, acknowledge, reclaim, dead-letter."""

import asyncio
import random
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

import structlog
from pydantic import BaseModel, ConfigDict, Field
from redis.asyncio import Redis
from redis.exceptions import ResponseError
from redis.typing import EncodableT, FieldT

logger = structlog.get_logger(__name__)

# XREADGROUP reply: [(stream, [(entry id, fields), ...]), ...], or None when the block timed out.
type _ReadReply = list[tuple[bytes, list[tuple[bytes, dict[bytes, bytes]]]]] | None


class ConsumerOptions(BaseModel):
    model_config = ConfigDict(frozen=True)

    batch_size: int = Field(default=1_000, gt=0)
    # A blocking read returns as soon as messages arrive, or after this long with none.
    block_ms: int = Field(default=1_000, gt=0)
    # A message left unacknowledged this long belongs to a worker that died or is stuck.
    claim_idle_ms: int = Field(default=60_000, ge=0)
    max_deliveries: int = Field(default=5, gt=0)
    dead_letter_max_len: int = Field(default=100_000, gt=0)
    retry_backoff_base_s: float = Field(default=0.5, gt=0)
    retry_backoff_cap_s: float = Field(default=30.0, gt=0)


@dataclass(frozen=True, slots=True)
class StreamMessage:
    id: str
    fields: Mapping[bytes, bytes]


class StoreUnavailableError(Exception):
    """The handler's store cannot be reached: the batch is retried in place, not redelivered."""


class StreamConsumer(ABC):
    """At-least-once processing of one Redis stream by a consumer group.

    A batch is acknowledged only after `handle_batch` returns, so a worker that dies mid-batch
    loses nothing: its messages stay pending and another worker claims them once idle. Each
    claim counts as a delivery, and a message that was delivered `max_deliveries` times without
    being processed is moved to the dead-letter stream instead of blocking the queue forever.
    A store outage is retried in place with backoff and does not count as a delivery, so an
    outage delays messages but never dead-letters them.
    """

    def __init__(
        self,
        redis: Redis,
        *,
        stream: str,
        group: str,
        consumer: str,
        dead_letter_stream: str,
        options: ConsumerOptions,
        rng: random.Random | None = None,
    ) -> None:
        self._redis = redis
        self._stream = stream
        self._group = group
        self._consumer = consumer
        self._dead_letter_stream = dead_letter_stream
        self._options = options
        self._rng = rng or random.Random()  # noqa: S311 - retry jitter, not security
        self._claim_cursor = "0-0"
        self._stopping = asyncio.Event()

    @abstractmethod
    async def handle_batch(self, messages: Sequence[StreamMessage]) -> Mapping[str, str]:
        """Process the batch; return `{message id: reason}` for messages that can never succeed.

        Raise `StoreUnavailableError` when the destination is unreachable. Any other exception
        leaves the whole batch pending for redelivery.
        """

    async def run(self) -> None:
        await self.create_group()
        while not self._stopping.is_set():
            await self.process_next_batch()

    def stop(self) -> None:
        """Finish the batch in hand, then return from `run`."""
        self._stopping.set()

    async def create_group(self) -> None:
        """Create the group, and the stream, if missing; a new group starts at the oldest entry."""
        try:
            await self._redis.xgroup_create(self._stream, self._group, id="0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def process_next_batch(self) -> int:
        """Handle one batch, reclaimed messages first; return how many messages it held."""
        messages = await self._claim_stale() or await self._read_new()
        if messages:
            await self._process(messages)
        return len(messages)

    async def _claim_stale(self) -> list[StreamMessage]:
        cursor, entries, *_ = await self._redis.xautoclaim(
            self._stream,
            self._group,
            self._consumer,
            min_idle_time=self._options.claim_idle_ms,
            start_id=self._claim_cursor,
            count=self._options.batch_size,
        )
        self._claim_cursor = cursor
        claimed = [_message(entry_id, fields) for entry_id, fields in entries]
        if not claimed:
            return []
        deliveries = await self._delivery_counts(claimed)
        limit = self._options.max_deliveries
        exhausted = {
            message.id: f"not processed after {deliveries[message.id] - 1} deliveries"
            for message in claimed
            if deliveries[message.id] > limit
        }
        if exhausted:
            await self._dead_letter(claimed, exhausted)
        return [message for message in claimed if message.id not in exhausted]

    async def _delivery_counts(self, messages: Sequence[StreamMessage]) -> dict[str, int]:
        async with self._redis.pipeline(transaction=False) as pipe:
            for message in messages:
                pipe.xpending_range(self._stream, self._group, message.id, message.id, count=1)
            pending = await pipe.execute()
        # A message acknowledged meanwhile by a slow worker has no pending entry: count it as new.
        return {
            message.id: entry[0]["times_delivered"] if entry else 1
            for message, entry in zip(messages, pending, strict=True)
        }

    async def _read_new(self) -> list[StreamMessage]:
        reply = cast(
            _ReadReply,
            await self._redis.xreadgroup(
                self._group,
                self._consumer,
                {self._stream: ">"},
                count=self._options.batch_size,
                block=self._options.block_ms,
            ),
        )
        return [
            _message(entry_id, fields) for _, entries in reply or [] for entry_id, fields in entries
        ]

    async def _process(self, messages: list[StreamMessage]) -> None:
        rejected = await self._handle_with_retry(messages)
        if rejected is None:
            return
        if rejected:
            await self._dead_letter(messages, rejected)
        processed = [message.id for message in messages if message.id not in rejected]
        if processed:
            await self._redis.xack(self._stream, self._group, *processed)

    async def _handle_with_retry(self, messages: list[StreamMessage]) -> Mapping[str, str] | None:
        """The handler's verdict, or None when the batch must stay pending."""
        attempt = 0
        while True:
            try:
                return await self.handle_batch(messages)
            except StoreUnavailableError as exc:
                delay_s = self._backoff_s(attempt)
                logger.warning(
                    "stream_store_unavailable",
                    stream=self._stream,
                    error=str(exc),
                    retry_in_s=round(delay_s, 3),
                )
                if await self._stopped_within(delay_s):
                    return None
                attempt += 1
            except Exception:
                logger.exception("stream_batch_failed", stream=self._stream, messages=len(messages))
                return None

    def _backoff_s(self, attempt: int) -> float:
        # Full jitter keeps several workers from retrying against a recovering store in step.
        cap_s = min(
            self._options.retry_backoff_cap_s, self._options.retry_backoff_base_s * 2**attempt
        )
        return self._rng.uniform(0, cap_s)

    async def _stopped_within(self, delay_s: float) -> bool:
        try:
            async with asyncio.timeout(delay_s):
                await self._stopping.wait()
        except TimeoutError:
            return False
        return True

    async def _dead_letter(
        self, messages: Sequence[StreamMessage], reasons: Mapping[str, str]
    ) -> None:
        dead = [message for message in messages if message.id in reasons]
        # One transaction: a message is either moved (copied and acknowledged) or left pending.
        async with self._redis.pipeline(transaction=True) as pipe:
            for message in dead:
                entry: dict[FieldT, EncodableT] = dict(message.fields.items())
                entry[b"source_id"] = message.id
                entry[b"reason"] = reasons[message.id]
                pipe.xadd(
                    self._dead_letter_stream,
                    entry,
                    maxlen=self._options.dead_letter_max_len,
                    approximate=True,
                )
            pipe.xack(self._stream, self._group, *(message.id for message in dead))
            await pipe.execute()
        for message in dead:
            logger.warning(
                "stream_message_dead_lettered",
                stream=self._stream,
                message_id=message.id,
                reason=reasons[message.id],
            )


def _message(entry_id: bytes | str, fields: Mapping[bytes, bytes]) -> StreamMessage:
    message_id = entry_id.decode() if isinstance(entry_id, bytes) else entry_id
    return StreamMessage(id=message_id, fields=fields)
