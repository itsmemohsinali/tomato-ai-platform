import asyncio

import httpx
from prometheus_client import REGISTRY
from starlette.types import Receive, Scope, Send

from tomato_gateway.overhead import CHAT_PATH, OverheadMiddleware, provider_clock

PROVIDER_S = 0.2


def _sample(name: str, stream: str) -> float:
    return REGISTRY.get_sample_value(f"gateway_overhead_seconds_{name}", {"stream": stream}) or 0.0


def _app(*, status: int = 200, report_provider_time: bool = True, stream: bool = False):  # type: ignore[no-untyped-def]
    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        await asyncio.sleep(PROVIDER_S)  # stands in for the provider call
        if report_provider_time:
            provider_clock(scope.get("state", {})).add(PROVIDER_S)
        content_type = b"text/event-stream" if stream else b"application/json"
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [(b"content-type", content_type)],
            }
        )
        await send({"type": "http.response.body", "body": b"{}", "more_body": True})
        await asyncio.sleep(PROVIDER_S)  # later chunks are not part of the overhead
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    return app


async def _post(app, path: str = CHAT_PATH) -> None:  # type: ignore[no-untyped-def]
    transport = httpx.ASGITransport(app=OverheadMiddleware(app))
    async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
        await client.post(path, json={})


async def test_provider_time_is_left_out_of_the_overhead() -> None:
    count, total = _sample("count", "false"), _sample("sum", "false")
    await _post(_app())
    assert _sample("count", "false") == count + 1
    assert _sample("sum", "false") - total < 0.05


async def test_time_not_reported_as_provider_time_counts_as_overhead() -> None:
    total = _sample("sum", "false")
    await _post(_app(report_provider_time=False))
    assert PROVIDER_S <= _sample("sum", "false") - total < 2 * PROVIDER_S


async def test_streams_are_measured_to_their_first_byte_under_their_own_label() -> None:
    count, total = _sample("count", "true"), _sample("sum", "true")
    await _post(_app(stream=True))
    assert _sample("count", "true") == count + 1
    assert _sample("sum", "true") - total < 0.05


async def test_failed_requests_and_other_paths_are_not_measured() -> None:
    before = _sample("count", "false")
    await _post(_app(status=503))
    await _post(_app(), path="/v1/models")
    assert _sample("count", "false") == before
