"""Provider health shared by all gateway replicas: circuit breaker, 429 cooldown, TTFT stats.

All state lives in Redis (keys with TTLs, transitions in Lua), so every replica sees the same
breaker, and nothing in this process runs on a timer.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import structlog
from redis.asyncio import Redis
from redis.asyncio.client import Pipeline
from redis.exceptions import RedisError

from tomato_gateway.settings import BreakerSettings

logger = structlog.get_logger(__name__)

SCRIPTS_DIR = Path(__file__).parent / "redis_scripts"


class BreakerState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CallOutcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"


@dataclass(frozen=True, slots=True)
class ProviderHealth:
    state: BreakerState = BreakerState.CLOSED
    is_cooling_down: bool = False


HEALTHY = ProviderHealth()


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    """Provider health and deployment TTFT averages read once at the start of a request."""

    providers: Mapping[str, ProviderHealth] = field(default_factory=dict)
    ttft_ms: Mapping[str, float] = field(default_factory=dict)

    def of(self, provider: str) -> ProviderHealth:
        return self.providers.get(provider, HEALTHY)


# Every key of one provider shares the `{provider}` hash tag, so each Lua script touches a
# single cluster slot.
def _state_key(provider: str) -> str:
    return f"cb:{{{provider}}}"


def _window_key(provider: str) -> str:
    return f"cb:{{{provider}}}:win"


def _open_key(provider: str) -> str:
    return f"cb:{{{provider}}}:open"


def _probe_key(provider: str) -> str:
    return f"cb:{{{provider}}}:probe"


def _cooldown_key(provider: str) -> str:
    return f"cooldown:{{{provider}}}"


def _ttft_key(deployment_id: str) -> str:
    return f"stats:ttft:{{{deployment_id}}}"


def _load(name: str) -> str:
    return (SCRIPTS_DIR / name).read_text(encoding="utf-8")


class CircuitBreakerClient:
    def __init__(
        self,
        redis: Redis,
        settings: BreakerSettings,
        *,
        ttft_alpha: float,
        ttft_ttl_s: int,
    ) -> None:
        self._redis = redis
        self._settings = settings
        self._ttft_alpha = ttft_alpha
        self._ttft_ttl_ms = ttft_ttl_s * 1000
        self._record_outcome = redis.register_script(_load("record_breaker_outcome.lua"))
        self._release_probe = redis.register_script(_load("release_probe.lua"))
        self._record_ttft = redis.register_script(_load("record_ttft.lua"))

    async def read_health(
        self, providers: Collection[str], deployment_ids: Sequence[str]
    ) -> HealthSnapshot:
        """One pipelined round trip. Fails open: if Redis is unreachable every provider is
        treated as healthy, because routing must keep working through a Redis blip."""
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                health = self.queue_health_reads(pipe, providers, deployment_ids)
                results = await pipe.execute()
        except RedisError as exc:
            logger.warning("breaker_state_unavailable", error=str(exc))
            return HealthSnapshot()
        return health(results)

    @staticmethod
    def queue_health_reads(
        pipe: Pipeline, providers: Collection[str], deployment_ids: Sequence[str]
    ) -> Callable[[Sequence[Any]], HealthSnapshot]:
        """Add the health reads to `pipe`, so they can share a round trip with other reads;
        the returned function turns their results into a snapshot."""
        ordered = sorted(providers)
        for provider in ordered:
            pipe.exists(_open_key(provider))
            pipe.hget(_state_key(provider), "tripped")
            pipe.exists(_cooldown_key(provider))
        if deployment_ids:
            pipe.mget([_ttft_key(deployment_id) for deployment_id in deployment_ids])

        def snapshot(results: Sequence[Any]) -> HealthSnapshot:
            health: dict[str, ProviderHealth] = {}
            for index, provider in enumerate(ordered):
                is_open, tripped, cooling_down = results[index * 3 : index * 3 + 3]
                if is_open:
                    state = BreakerState.OPEN
                elif tripped:
                    state = BreakerState.HALF_OPEN
                else:
                    state = BreakerState.CLOSED
                health[provider] = ProviderHealth(state, bool(cooling_down))
            ttft_values = results[len(ordered) * 3] if deployment_ids else []
            ttft_ms = {
                deployment_id: float(value)
                for deployment_id, value in zip(deployment_ids, ttft_values, strict=True)
                if value is not None
            }
            return HealthSnapshot(health, ttft_ms)

        return snapshot

    async def try_acquire_probe(self, provider: str, token: str) -> bool:
        """Only one request at a time may test a half-open provider. Fails open."""
        try:
            acquired = await self._redis.set(
                _probe_key(provider), token, nx=True, px=self._settings.probe_ttl_ms
            )
        except RedisError as exc:
            logger.warning("breaker_state_unavailable", error=str(exc))
            return True
        return bool(acquired)

    async def release_probe(self, provider: str, token: str) -> None:
        await self._release_probe(keys=[_probe_key(provider)], args=[token])

    async def record_outcome(
        self, provider: str, outcome: CallOutcome, probe_token: str | None = None
    ) -> None:
        settings = self._settings
        state, transition = await self._record_outcome(
            keys=[
                _state_key(provider),
                _window_key(provider),
                _open_key(provider),
                _probe_key(provider),
            ],
            args=[
                outcome.value,
                probe_token or "",
                settings.window_s,
                settings.min_calls,
                settings.failure_rate_pct,
                settings.consecutive_failures,
                settings.cooldown_ms,
                settings.max_cooldown_ms,
                settings.probe_successes,
                settings.max_cooldown_ms * 2,
            ],
        )
        if transition:
            log = logger.info if transition == b"closed" else logger.warning
            log(
                "circuit_breaker_changed",
                provider=provider,
                state=state.decode(),
                transition=transition.decode(),
            )

    async def cool_down(self, provider: str, seconds: float) -> None:
        """A 429 means busy, not broken: skip the provider for a while without tripping."""
        await self._redis.set(_cooldown_key(provider), 1, px=max(1, int(seconds * 1000)))

    async def record_ttft(self, deployment_id: str, ttft_ms: float) -> None:
        await self._record_ttft(
            keys=[_ttft_key(deployment_id)],
            args=[round(ttft_ms, 1), self._ttft_alpha, self._ttft_ttl_ms],
        )
