import socket
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

import httpx
import pytest

pytestmark = pytest.mark.integration

StartGateway = Callable[..., AbstractAsyncContextManager[httpx.AsyncClient]]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


async def test_metrics_are_served_on_the_internal_port_only(start_gateway: StartGateway) -> None:
    port = _free_port()

    async with start_gateway(metrics_port=port) as http:
        public = await http.get("/metrics")
        async with httpx.AsyncClient() as internal:
            scraped = await internal.get(f"http://127.0.0.1:{port}/metrics")

    assert public.status_code == 404
    assert scraped.status_code == 200
    assert "cache_requests_total" in scraped.text


async def test_metrics_server_stops_with_the_gateway(start_gateway: StartGateway) -> None:
    port = _free_port()
    async with start_gateway(metrics_port=port):
        pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
