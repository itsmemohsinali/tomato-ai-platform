"""The MCP server: Streamable HTTP at `/mcp`, behind a token."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import clickhouse_connect
import httpx
from clickhouse_connect.driver.asyncclient import AsyncClient
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount, Route

from tomato_common.logging import configure_logging
from tomato_mcp.auth import HEALTH_PATH, TokenAuth
from tomato_mcp.figures import ClickHouseFactory, Figures
from tomato_mcp.platform_api import PlatformApi
from tomato_mcp.settings import McpSettings
from tomato_mcp.tools import INSTRUCTIONS, add_tools


def _clickhouse_factory(settings: McpSettings) -> ClickHouseFactory:
    async def connect() -> AsyncClient:
        return await clickhouse_connect.get_async_client(
            dsn=settings.clickhouse_url.get_secret_value(),
            connect_timeout=settings.clickhouse_timeout_s,
            send_receive_timeout=settings.clickhouse_timeout_s,
        )

    return connect


async def _healthz(_: Request) -> Response:
    return JSONResponse({"status": "ok"})


def create_app(
    settings: McpSettings | None = None,
    clickhouse: ClickHouseFactory | None = None,
    control_plane: httpx.AsyncBaseTransport | None = None,
) -> Starlette:
    """`clickhouse` and `control_plane` replace the network in tests."""
    settings = settings or McpSettings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    figures = Figures(clickhouse or _clickhouse_factory(settings), settings.max_parallel_queries)
    platform = PlatformApi(
        httpx.AsyncClient(
            base_url=settings.control_plane_url,
            headers={"Authorization": f"Bearer {settings.admin_token.get_secret_value()}"},
            timeout=settings.control_plane_timeout_s,
            transport=control_plane,
        )
    )
    server = MCPServer("tomato-ai-platform", instructions=INSTRUCTIONS, log_level=None)
    add_tools(server, figures, platform)
    host = settings.mcp_public_host
    mcp_app = server.streamable_http_app(
        # Nothing is remembered between calls, so a restart or a second replica loses nothing.
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=[host, f"{host}:*"], allowed_origins=[f"https://{host}"]
        ),
    )

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with mcp_app.router.lifespan_context(mcp_app):
            try:
                yield
            finally:
                await platform.close()
                await figures.close()

    return Starlette(
        routes=[Route(HEALTH_PATH, _healthz), Mount("/", app=mcp_app)],
        middleware=[Middleware(TokenAuth, token=settings.mcp_token.get_secret_value())],
        lifespan=lifespan,
    )
