"""Work that must not delay the response, such as breaker and latency bookkeeping."""

import asyncio
from collections.abc import Coroutine
from typing import Any

import structlog

logger = structlog.get_logger(__name__)


class BackgroundTasks:
    """Runs coroutines without awaiting them, keeping a reference so none is lost mid-flight.

    Failures are logged, never raised. The set is bounded: past the limit new work is dropped,
    because bookkeeping must never grow memory without bound under a Redis slowdown.
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._tasks: set[asyncio.Task[None]] = set()

    def spawn(self, work: Coroutine[Any, Any, None], name: str) -> None:
        if len(self._tasks) >= self._limit:
            work.close()
            logger.warning("background_task_dropped", task=name)
            return
        task = asyncio.create_task(work, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    async def drain(self, timeout_s: float) -> None:
        """Wait for pending work on shutdown, up to `timeout_s`."""
        if self._tasks:
            await asyncio.wait(set(self._tasks), timeout=timeout_s)

    def _finished(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.warning("background_task_failed", task=task.get_name(), error=repr(error))
