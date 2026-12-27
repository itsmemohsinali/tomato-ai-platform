"""Load test (G2): concurrent streaming clients against the gateway, overhead measured twice.

1. The gateway's own `gateway_overhead_seconds{stream="true"}` histogram, scraped from its
   internal metrics port before and after the run (provider time excluded inside the gateway).
2. A cross-check from outside: each client's time to the first content chunk minus the fixed
   first-chunk delay programmed into the mock provider. It also contains the network and the
   mock's own work, so it is an upper bound.

    uv run python tools/loadtest/stream_load.py --api-key "$KEY" \
        --gateway-url http://127.0.0.1:8002 --metrics-url http://127.0.0.1:9101/metrics \
        --mock-url http://127.0.0.1:8101

Several gateways: give `--gateway-url` and `--metrics-url` one address per process.
Run it against mock providers only: it sends thousands of requests.
"""

import argparse
import asyncio
import json
import math
import os
import platform
import random
import re
import statistics
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

METRIC = "gateway_overhead_seconds"
SAMPLE = re.compile(r"^(?P<name>\w+)\{(?P<labels>[^}]*)\}\s+(?P<value>\S+)$")
LABEL = re.compile(r'(\w+)="([^"]*)"')
PERCENTILES = (50, 95, 99)
TOP_BUCKET_S = 1.0  # highest finite bucket of the gateway histogram


@dataclass
class Histogram:
    """Cumulative bucket counts by upper bound, plus count and sum, for one label set."""

    buckets: dict[float, float] = field(default_factory=dict)
    count: float = 0.0
    total: float = 0.0

    def minus(self, earlier: "Histogram") -> "Histogram":
        return Histogram(
            {bound: n - earlier.buckets.get(bound, 0.0) for bound, n in self.buckets.items()},
            self.count - earlier.count,
            self.total - earlier.total,
        )

    def add(self, other: "Histogram") -> None:
        for bound, n in other.buckets.items():
            self.buckets[bound] = self.buckets.get(bound, 0.0) + n
        self.count += other.count
        self.total += other.total

    def quantile(self, q: float) -> float:
        """Linear interpolation inside the bucket holding the q-th observation, as Prometheus'
        `histogram_quantile` does; exact only to the bucket width. Infinity means the
        observation lies above the highest finite bucket, so only a lower bound is known."""
        bounds = sorted(self.buckets)
        if not bounds or self.count <= 0:
            return math.nan
        rank = q * self.count
        lower, below = 0.0, 0.0
        for bound in bounds:
            cumulative = self.buckets[bound]
            if cumulative >= rank:
                if math.isinf(bound):
                    return math.inf
                inside = cumulative - below
                return lower + (bound - lower) * ((rank - below) / inside if inside else 0.0)
            lower, below = bound, cumulative
        return lower


def parse_histogram(text: str, stream: str) -> Histogram:
    histogram = Histogram()
    for line in text.splitlines():
        match = SAMPLE.match(line)
        if not match or not match["name"].startswith(METRIC):
            continue
        labels = dict(LABEL.findall(match["labels"]))
        if labels.get("stream") != stream:
            continue
        value = float(match["value"])
        if match["name"] == f"{METRIC}_bucket":
            histogram.buckets[float(labels["le"])] = value
        elif match["name"] == f"{METRIC}_count":
            histogram.count = value
        elif match["name"] == f"{METRIC}_sum":
            histogram.total = value
    return histogram


def _ms(seconds: float) -> float | str:
    """Milliseconds, or a lower bound when the quantile is above the top histogram bucket."""
    return f">{1000 * TOP_BUCKET_S:g}" if math.isinf(seconds) else round(1000 * seconds, 2)


def percentile(values: list[float], pct: int) -> float:
    if not values:
        return math.nan
    ordered = sorted(values)
    index = max(0, math.ceil(pct / 100 * len(ordered)) - 1)
    return ordered[index]


@dataclass
class Run:
    requests: int = 0
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    ttfb_s: list[float] = field(default_factory=list)
    total_s: list[float] = field(default_factory=list)


async def scrape(metrics_urls: list[str]) -> Histogram:
    """The streaming overhead histogram, added up over every gateway process."""
    combined = Histogram()
    async with httpx.AsyncClient(timeout=10) as scraper:
        for url in metrics_urls:
            combined.add(parse_histogram((await scraper.get(url)).text, "true"))
    return combined


async def client_loop(
    http: httpx.AsyncClient, base_url: str, args: argparse.Namespace, run: Run, stop_at: float
) -> None:
    headers = {"Authorization": f"Bearer {args.api_key}", "X-Tomato-Route": args.route}
    marker = f"[mock:words={args.answer_words}] " if args.answer_words else ""
    while time.monotonic() < stop_at:
        if args.pause_ms:
            # Random around the average, so the clients do not all send at the same instant.
            await asyncio.sleep(random.uniform(0, 2 * args.pause_ms / 1000))  # noqa: S311
        # A unique message per request: a cache hit would skip the provider and skew both sides.
        body = {
            "model": args.model,
            "stream": True,
            "messages": [
                {"role": "user", "content": f"{marker}Load test {uuid.uuid4()}: say hello."}
            ],
        }
        started = time.perf_counter()
        first: float | None = None
        try:
            async with http.stream(
                "POST", f"{base_url}/v1/chat/completions", json=body, headers=headers
            ) as r:
                if r.status_code != 200:
                    await r.aread()
                    run.errors[f"http_{r.status_code}"] += 1
                    continue
                async for line in r.aiter_lines():
                    if first is None and line.startswith("data: {") and '"choices"' in line:
                        first = time.perf_counter() - started
                    if '"error"' in line and line.startswith("data: {"):
                        run.errors["stream_error"] += 1
        except httpx.HTTPError as exc:
            run.errors[type(exc).__name__] += 1
            continue
        finally:
            run.requests += 1
        if first is None:
            run.errors["no_content"] += 1
            continue
        run.ttfb_s.append(first)
        run.total_s.append(time.perf_counter() - started)


async def program_mock(mock_url: str, providers: list[str], first_chunk_ms: int) -> None:
    async with httpx.AsyncClient(base_url=mock_url, timeout=10) as mock:
        (await mock.delete("/_program")).raise_for_status()
        for provider in providers:
            behaviour = {"provider": provider, "mode": "slow_first_chunk", "value": first_chunk_ms}
            (await mock.post("/_program", json=behaviour)).raise_for_status()


async def main(args: argparse.Namespace) -> dict[str, Any]:
    if args.mock_url:
        await program_mock(args.mock_url, args.providers, args.first_chunk_ms)
    before = await scrape(args.metrics_url)
    limits = httpx.Limits(
        max_connections=args.concurrency + 10, max_keepalive_connections=args.concurrency + 10
    )
    run = Run()
    # Each client stays on one gateway; with several, they are shared out evenly.
    urls = [args.gateway_url[i % len(args.gateway_url)] for i in range(args.concurrency)]
    async with httpx.AsyncClient(timeout=60, limits=limits) as http:
        if args.warmup_s:
            await asyncio.gather(
                *(
                    client_loop(http, url, args, Run(), time.monotonic() + args.warmup_s)
                    for url in urls
                )
            )
            before = await scrape(args.metrics_url)
        started = time.monotonic()
        stop_at = started + args.duration_s
        await asyncio.gather(*(client_loop(http, url, args, run, stop_at) for url in urls))
        elapsed = time.monotonic() - started
    after = await scrape(args.metrics_url)
    if args.mock_url:
        async with httpx.AsyncClient(base_url=args.mock_url, timeout=10) as mock:
            await mock.delete("/_program")

    measured = after.minus(before)
    delay_s = args.first_chunk_ms / 1000
    cross_check = [max(0.0, ttfb - delay_s) for ttfb in run.ttfb_s]
    errors = sum(run.errors.values())
    return {
        "gateways": len(args.gateway_url),
        "concurrency": args.concurrency,
        "pause_ms": args.pause_ms,
        "answer_words": args.answer_words,
        "duration_s": round(elapsed, 1),
        "requests": run.requests,
        "throughput_rps": round(run.requests / elapsed, 1),
        "errors": dict(run.errors),
        "error_rate": round(errors / run.requests, 4) if run.requests else None,
        "gateway_histogram_ms": {
            "observations": int(measured.count),
            "mean": round(1000 * measured.total / measured.count, 2) if measured.count else None,
            **{f"p{p}": _ms(measured.quantile(p / 100)) for p in PERCENTILES},
        },
        "client_cross_check_ms": {
            "mean": round(1000 * statistics.fmean(cross_check), 2) if cross_check else None,
            **{f"p{p}": round(1000 * percentile(cross_check, p), 2) for p in PERCENTILES},
        },
        "client_ttfb_ms_p50": round(1000 * percentile(run.ttfb_s, 50), 1),
        "client_total_ms_p50": round(1000 * percentile(run.total_s, 50), 1),
        "first_chunk_delay_ms": args.first_chunk_ms,
        "machine": {
            "platform": platform.platform(),
            "processor": platform.processor() or platform.machine(),
            "cpus": os.cpu_count(),
            "python": platform.python_version(),
        },
    }


def brief(result: dict[str, Any]) -> str:
    overhead = result["gateway_histogram_ms"]
    return (
        f"{result['gateways']} gateways, {result['concurrency']} streams, "
        f"{result['answer_words'] or 'a few'} words per answer: "
        f"{result['throughput_rps']} requests/s, errors {result['errors'] or 'none'}, "
        f"overhead p50 {overhead['p50']} ms, p95 {overhead['p95']} ms, p99 {overhead['p99']} ms"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--gateway-url", nargs="+", default=["http://127.0.0.1:8002"])
    parser.add_argument("--metrics-url", nargs="+", default=["http://127.0.0.1:9101/metrics"])
    parser.add_argument("--mock-url", default="", help="program the mock's first-chunk delay")
    parser.add_argument("--providers", nargs="+", default=["openai", "anthropic", "gemini"])
    parser.add_argument("--api-key", default=os.environ.get("TOMATO_LOADTEST_API_KEY", ""))
    parser.add_argument("--model", default="auto")
    parser.add_argument("--route", default="default")
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument(
        "--pause-ms", type=int, default=0, help="average wait before a client's request"
    )
    parser.add_argument(
        "--answer-words", type=int, default=0, help="long answers, streamed at a model's speed"
    )
    parser.add_argument("--duration-s", type=float, default=60.0)
    parser.add_argument("--warmup-s", type=float, default=5.0)
    parser.add_argument("--first-chunk-ms", type=int, default=200)
    parser.add_argument("--brief", action="store_true", help="print one line")
    parser.add_argument("--json", default="", help="also write the result to this file")
    args = parser.parse_args()
    if not args.api_key:
        parser.error("pass --api-key or set TOMATO_LOADTEST_API_KEY")
    return args


if __name__ == "__main__":
    arguments = parse_args()
    result = asyncio.run(main(arguments))
    text = json.dumps(result, indent=2)
    sys.stdout.write((brief(result) if arguments.brief else text) + "\n")
    if arguments.json:
        Path(arguments.json).write_text(text + "\n", encoding="utf-8")
