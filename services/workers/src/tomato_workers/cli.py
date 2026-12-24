"""Worker entrypoints: `tomato-workers <worker>`, one worker per process."""

import argparse
import asyncio
import contextlib
import signal
from collections.abc import Sequence

import clickhouse_connect
import httpx
import structlog
from clickhouse_connect.driver.asyncclient import AsyncClient
from redis.asyncio import Redis

from tomato_common.logging import configure_logging
from tomato_common.streams import ConsumerOptions, StreamConsumer
from tomato_workers.settings import WorkerSettings
from tomato_workers.shadow import ShadowReplayer
from tomato_workers.traces import TraceWriter

logger = structlog.get_logger(__name__)

REDIS_HEALTH_CHECK_INTERVAL_S = 30


def _redis(settings: WorkerSettings, options: ConsumerOptions) -> Redis:
    return Redis.from_url(
        settings.redis_state_url,
        # Reads block for up to `block_ms` by design; the timeout covers that plus a margin.
        socket_timeout=options.block_ms / 1000 + settings.redis_timeout_s,
        socket_connect_timeout=settings.redis_timeout_s,
        health_check_interval=REDIS_HEALTH_CHECK_INTERVAL_S,
    )


async def _clickhouse(settings: WorkerSettings) -> AsyncClient:
    return await clickhouse_connect.get_async_client(
        host=settings.clickhouse_host,
        port=settings.clickhouse_port,
        username=settings.clickhouse_user,
        password=settings.clickhouse_password.get_secret_value(),
        database=settings.clickhouse_database,
        secure=settings.clickhouse_secure,
        connect_timeout=settings.clickhouse_connect_timeout_s,
        send_receive_timeout=settings.clickhouse_timeout_s,
    )


async def run_trace_writer(settings: WorkerSettings) -> None:
    redis = _redis(settings, settings.stream)
    clickhouse = await _clickhouse(settings)
    writer = TraceWriter(
        redis, clickhouse, consumer=settings.consumer_name, options=settings.stream
    )
    _stop_on_signals(writer)
    logger.info("trace_writer_started", consumer=settings.consumer_name)
    try:
        await writer.run()
    finally:
        await clickhouse.close()
        await redis.aclose()
    logger.info("trace_writer_stopped", consumer=settings.consumer_name)


async def run_shadow_replayer(settings: WorkerSettings) -> None:
    api_key = settings.shadow_api_key.get_secret_value()
    if not api_key:
        raise SystemExit("TOMATO_SHADOW_API_KEY is not set: create the platform-shadow team first")
    redis = _redis(settings, settings.shadow_stream)
    clickhouse = await _clickhouse(settings)
    gateway = httpx.AsyncClient(
        base_url=settings.gateway_url,
        timeout=settings.shadow_timeout_s,
        limits=httpx.Limits(max_connections=settings.shadow_concurrency),
    )
    replayer = ShadowReplayer(
        redis,
        clickhouse,
        gateway,
        api_key=api_key,
        concurrency=settings.shadow_concurrency,
        consumer=settings.consumer_name,
        options=settings.shadow_stream,
    )
    _stop_on_signals(replayer)
    logger.info("shadow_replayer_started", consumer=settings.consumer_name)
    try:
        await replayer.run()
    finally:
        await gateway.aclose()
        await clickhouse.close()
        await redis.aclose()
    logger.info("shadow_replayer_stopped", consumer=settings.consumer_name)


def _stop_on_signals(consumer: StreamConsumer) -> None:
    """SIGTERM (container stop) lets the batch in hand finish before the process exits."""
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        # Windows event loops have no signal handlers; Ctrl+C still stops the process there.
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal_number, consumer.stop)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tomato-workers", description=__doc__)
    parser.add_argument(
        "worker",
        choices=["trace", "shadow"],
        help="trace: stream:traces -> ClickHouse; shadow: replay stream:shadow on the candidate",
    )
    worker = parser.parse_args(argv).worker
    settings = WorkerSettings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    asyncio.run(run_trace_writer(settings) if worker == "trace" else run_shadow_replayer(settings))
