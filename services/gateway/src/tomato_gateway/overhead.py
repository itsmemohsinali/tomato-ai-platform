"""Gateway overhead: the time a chat request spends in the gateway itself, provider time excluded.

Overhead = (request arrival → first response byte written) - provider time, where provider time
is every provider call up to the answer (failed attempts included) and the backoff between
retries: those depend on the provider, not on the gateway. For a single attempt this equals
(arrival → provider request sent) + (provider first byte → that byte written to the client). A
cache hit has no provider time, so the whole request counts.
"""

import time
from dataclasses import dataclass

from prometheus_client import Histogram
from starlette.types import ASGIApp, Message, Receive, Scope, Send

CHAT_PATH = "/v1/chat/completions"
PROVIDER_CLOCK_KEY = "provider_clock"

# Fine buckets below 50 ms, where the target (p95 < 50 ms, realistic < 15 ms) is decided.
GATEWAY_OVERHEAD = Histogram(
    "gateway_overhead_seconds",
    "Time a successful chat request spends in the gateway until its first byte, provider "
    "time excluded.",
    ["stream"],
    buckets=(0.001, 0.0025, 0.005, 0.0075, 0.01, 0.015, 0.02, 0.03, 0.05, 0.075, 0.1, 0.25, 1.0),
)


@dataclass(slots=True)
class ProviderClock:
    """Provider time of one request, added to by the attempt runner."""

    seconds: float = 0.0

    def add(self, seconds: float) -> None:
        self.seconds += seconds


def provider_clock(state: dict[str, object]) -> ProviderClock:
    """The request's clock, as set by the middleware; a detached one when there is none."""
    clock = state.get(PROVIDER_CLOCK_KEY)
    return clock if isinstance(clock, ProviderClock) else ProviderClock()


class OverheadMiddleware:
    """Pure ASGI middleware, so it sees the exact moment the first body byte is sent; adds two
    clock reads per request."""

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] != CHAT_PATH or scope["method"] != "POST":
            await self._app(scope, receive, send)
            return
        arrived = time.perf_counter()
        clock = ProviderClock()
        scope.setdefault("state", {})[PROVIDER_CLOCK_KEY] = clock
        status = 0
        stream = False
        measured = False

        async def timed_send(message: Message) -> None:
            nonlocal status, stream, measured
            if message["type"] == "http.response.start":
                status = message["status"]
                stream = any(
                    name == b"content-type" and value.startswith(b"text/event-stream")
                    for name, value in message.get("headers", [])
                )
            elif message["type"] == "http.response.body" and not measured and message.get("body"):
                measured = True
                if status == 200:
                    overhead = time.perf_counter() - arrived - clock.seconds
                    GATEWAY_OVERHEAD.labels(stream=str(stream).lower()).observe(max(0.0, overhead))
            await send(message)

        await self._app(scope, receive, timed_send)
