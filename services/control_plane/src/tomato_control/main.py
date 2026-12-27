from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

import clickhouse_connect
import httpx
import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.responses import Response

from tomato_common.api_keys import ApiKeySigner
from tomato_common.logging import configure_logging
from tomato_control.admin_api import install_admin_api
from tomato_control.analytics import Analytics, ClickHouseFactory
from tomato_control.api import ControlPlane, eval_router, health_router
from tomato_control.db import create_engine
from tomato_control.evals import EvalService
from tomato_control.projection import ConfigProjector
from tomato_control.prompt_registry import PromptService
from tomato_control.providers import ProviderService
from tomato_control.services import AuditService, CatalogService, TeamService
from tomato_control.settings import ControlPlaneSettings

logger = structlog.get_logger(__name__)

REDIS_SOCKET_TIMEOUT_S = 2.0
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def clickhouse_factory(settings: ControlPlaneSettings) -> ClickHouseFactory | None:
    if settings.clickhouse_url is None:
        return None
    url = settings.clickhouse_url.get_secret_value()

    async def connect() -> AsyncClient:
        return await clickhouse_connect.get_async_client(
            dsn=url,
            connect_timeout=settings.clickhouse_timeout_s,
            send_receive_timeout=settings.clickhouse_timeout_s,
        )

    return connect


def build_control_plane(
    settings: ControlPlaneSettings, clickhouse: ClickHouseFactory | None = None
) -> ControlPlane:
    """`clickhouse` replaces the client made from `clickhouse_url`, e.g. by an embedded engine."""
    engine = create_engine(settings.database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    redis = Redis.from_url(
        settings.redis_state_url,
        socket_timeout=REDIS_SOCKET_TIMEOUT_S,
        socket_connect_timeout=REDIS_SOCKET_TIMEOUT_S,
    )
    projector = ConfigProjector(redis)
    signer = ApiKeySigner(
        settings.jwt_private_key.get_secret_value(),
        key_id=settings.jwt_signing_key_id,
        issuer=settings.jwt_issuer,
    )
    return ControlPlane(
        engine=engine,
        redis=redis,
        teams=TeamService(
            sessions,
            projector,
            signer,
            org_slug=settings.default_org_slug,
            org_name=settings.default_org_name,
            key_lifetime=timedelta(days=settings.api_key_lifetime_days),
        ),
        catalog=CatalogService(sessions, projector),
        prompts=PromptService(sessions, projector),
        audit=AuditService(sessions),
        evals=EvalService(sessions, redis),
        analytics=Analytics(clickhouse or clickhouse_factory(settings), sessions),
        providers=ProviderService(
            sessions,
            httpx.AsyncClient(base_url=settings.gateway_url, timeout=settings.gateway_timeout_s)
            if settings.gateway_url
            else None,
        ),
    )


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    control_plane = build_control_plane(app.state.settings, app.state.clickhouse_factory)
    app.state.control_plane = control_plane
    try:
        yield
    finally:
        await control_plane.providers.close()
        await control_plane.analytics.close()
        await control_plane.redis.aclose()
        await control_plane.engine.dispose()


async def _add_security_headers(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    response = await call_next(request)
    response.headers.update(SECURITY_HEADERS)
    return response


def create_app(
    settings: ControlPlaneSettings | None = None, clickhouse: ClickHouseFactory | None = None
) -> FastAPI:
    settings = settings or ControlPlaneSettings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    app = FastAPI(title="Tomato AI Control Plane", lifespan=_lifespan)
    app.state.settings = settings
    app.state.clickhouse_factory = clickhouse
    app.middleware("http")(_add_security_headers)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
    app.include_router(health_router)
    if settings.admin_token is not None:
        install_admin_api(app, settings.admin_token.get_secret_value())
    if settings.test_hooks_enabled:
        logger.warning("test_hooks_enabled", detail="never enable test hooks on a real tenant")
        app.include_router(eval_router)
    return app
