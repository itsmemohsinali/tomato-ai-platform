"""Load test for pages and read APIs: N readers opening the given paths in turn.

    uv run python tools/loadtest/read_load.py --base-url http://127.0.0.1:8001 \
        --header "Authorization: Bearer $TOMATO_ADMIN_TOKEN" /api/v1/teams /api/v1/dashboard

Sends GET requests only, so it changes nothing. For the Admin UI, pass the session cookie as
`--header "Cookie: ..."`.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import httpx


@dataclass
class PathResult:
    seconds: list[float] = field(default_factory=list)
    failures: Counter[str] = field(default_factory=Counter)

    def summary(self) -> dict[str, object]:
        # `quantiles` needs two values; one slow path may be read only once in a short run.
        cuts = statistics.quantiles(self.seconds * 2, n=20, method="inclusive")
        return {
            "requests": len(self.seconds),
            "p50_ms": round(1000 * cuts[9], 1),
            "p95_ms": round(1000 * cuts[18], 1),
            "failures": dict(self.failures),
        }


async def reader(
    http: httpx.AsyncClient,
    paths: list[str],
    offset: int,
    stop_at: float,
    results: dict[str, PathResult],
) -> None:
    """Each reader starts at a different path, so all paths are under load at once."""
    turn = offset
    while time.monotonic() < stop_at:
        path = paths[turn % len(paths)]
        turn += 1
        started = time.perf_counter()
        try:
            response = await http.get(path)
            if response.status_code != 200:
                results[path].failures[f"http_{response.status_code}"] += 1
        except httpx.HTTPError as exc:
            results[path].failures[type(exc).__name__] += 1
        results[path].seconds.append(time.perf_counter() - started)


async def main(args: argparse.Namespace) -> dict[str, object]:
    headers = dict(header.split(": ", 1) for header in args.header)
    results: dict[str, PathResult] = defaultdict(PathResult)
    async with httpx.AsyncClient(base_url=args.base_url, headers=headers, timeout=30) as http:
        stop_at = time.monotonic() + args.duration_s
        await asyncio.gather(
            *(reader(http, args.paths, i, stop_at, results) for i in range(args.concurrency))
        )
    total = sum(len(result.seconds) for result in results.values())
    return {
        "concurrency": args.concurrency,
        "requests": total,
        "throughput_rps": round(total / args.duration_s, 1),
        "paths": {path: results[path].summary() for path in args.paths if path in results},
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--header", action="append", default=[], help='"Name: value"; repeatable')
    parser.add_argument("--concurrency", type=int, default=10)
    parser.add_argument("--duration-s", type=float, default=15.0)
    parser.add_argument("paths", nargs="+")
    return parser.parse_args()


if __name__ == "__main__":
    sys.stdout.write(json.dumps(asyncio.run(main(parse_args())), indent=2) + "\n")
