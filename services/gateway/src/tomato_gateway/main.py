import asyncio
import contextlib
import random
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from prometheus_client import start_http_server
from redis.asyncio import Redis

from tomato_common.api_keys import ApiKeyVerifier
from tomato_common.logging import configure_logging
from tomato_gateway.api import Gateway, router
from tomato_gateway.auth import Authenticator
from tomato_gateway.background import BackgroundTasks
from tomato_gateway.breaker import CircuitBreakerClient
from tomato_gateway.cache import ResponseCache
from tomato_gateway.config_store import ConfigStore
from tomato_gateway.embeddings import EmbeddingClient
from tomato_gateway.errors import register_error_handlers
from tomato_gateway.internal_api import internal_router
from tomato_gateway.limits import LimitsClient
from tomato_gateway.overhead import OverheadMiddleware
from tomato_gateway.providers.registry import ProviderRegistry
from tomato_gateway.settings import GatewaySettings
from tomato_gateway.shadowing import ShadowEmitter
from tomato_gateway.tracing import TraceEmitter

logger = structlog.get_logger(__name__)

REDIS_HEALTH_CHECK_INTERVAL_S = 30
BACKGROUND_DRAIN_TIMEOUT_S = 5.0


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: GatewaySettings = app.state.settings
    redis = Redis.from_url(
        settings.redis_state_url,
        socket_timeout=settings.redis_timeout_s,
        socket_connect_timeout=settings.redis_timeout_s,
    )
    # Pub/sub blocks on reads by design, so it gets its own client without a socket timeout.
    subscriber = Redis.from_url(
        settings.redis_state_url, health_check_interval=REDIS_HEALTH_CHECK_INTERVAL_S
    )
    config_store = ConfigStore(redis, subscriber, settings.max_cached_teams)
    await config_store.load_catalog()
    listener = asyncio.create_task(config_store.listen_for_updates())
    providers = ProviderRegistry(settings)
    verifier = ApiKeyVerifier(settings.jwt_public_keys, settings.jwt_issuer)
    background = BackgroundTasks(settings.max_background_tasks)
    cache_redis = (
        Redis.from_url(
            settings.redis_cache_url,
            socket_timeout=settings.redis_cache_timeout_s,
            socket_connect_timeout=settings.redis_cache_timeout_s,
        )
        if settings.redis_cache_url
        else None
    )
    if cache_redis is None:
        logger.warning("response_cache_disabled", detail="TOMATO_REDIS_CACHE_URL is not set")
    embeddings = (
        EmbeddingClient(settings.tei_url) if cache_redis is not None and settings.tei_url else None
    )
    if embeddings is None:
        logger.warning("semantic_cache_disabled", detail="TOMATO_TEI_URL is not set")
    metrics = start_http_server(settings.metrics_port) if settings.metrics_port else None
    app.state.gateway = Gateway(
        settings=settings,
        redis=redis,
        config_store=config_store,
        authenticator=Authenticator(verifier, redis, config_store),
        providers=providers,
        breaker=CircuitBreakerClient(
            redis,
            settings.breaker,
            ttft_alpha=settings.ttft_ewma_alpha,
            ttft_ttl_s=settings.ttft_stats_ttl_s,
        ),
        limits=LimitsClient(
            redis,
            reservation_ttl_s=settings.budget_reservation_ttl_s,
            budget_fail_open_s=settings.budget_fail_open_s,
        ),
        traces=TraceEmitter(
            redis,
            background,
            max_len=settings.trace_stream_max_len,
            timeout_s=settings.trace_emit_timeout_s,
        ),
        shadows=ShadowEmitter(
            redis,
            background,
            max_len=settings.shadow_stream_max_len,
            timeout_s=settings.trace_emit_timeout_s,
        ),
        background=background,
        cache=(
            ResponseCache(
                cache_redis,
                background,
                timeout_s=settings.redis_cache_timeout_s,
                max_entry_bytes=settings.cache_max_entry_bytes,
                embeddings=embeddings,
                embed_timeout_s=settings.tei_timeout_s,
            )
            if cache_redis is not None
            else None
        ),
        rng=random.Random(),  # noqa: S311 - retry jitter, not security
    )
    try:
        yield
    finally:
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        await background.drain(BACKGROUND_DRAIN_TIMEOUT_S)
        await providers.aclose()
        await subscriber.aclose()
        await redis.aclose()
        if cache_redis is not None:
            await cache_redis.aclose()
        if embeddings is not None:
            await embeddings.aclose()
        if metrics is not None:
            server, _ = metrics
            # shutdown() blocks until the server's loop notices, so it runs off the event loop.
            await asyncio.to_thread(server.shutdown)
            server.server_close()


def create_app(settings: GatewaySettings | None = None) -> FastAPI:
    settings = settings or GatewaySettings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    app = FastAPI(
        title="Tomato AI Gateway",
        lifespan=_lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    if settings.test_hooks_enabled:
        logger.warning("test_hooks_enabled", detail="X-Tomato-Chaos is honoured on every request")
    register_error_handlers(app)
    app.include_router(router)
    app.include_router(internal_router)
    app.add_middleware(OverheadMiddleware)
    return app
