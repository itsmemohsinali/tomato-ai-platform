# ADR-0001: Python 3.13 + FastAPI for all backend services

**Status:** accepted · 2026-12-21

## Context

The gateway is network-bound: provider calls take hundreds of milliseconds to seconds, while gateway work per request (auth, routing, translation) is small. The brief asks for gateway overhead p95 under 50 ms. The team also has to build a control plane, workers, an agent and an MCP server.

## Decision

All backend services use Python 3.13, FastAPI on Uvicorn (uvloop, httptools), Pydantic v2, httpx (HTTP/2) and orjson, in one uv workspace. Provider calls use httpx directly, not provider SDKs.

## Consequences

- One language and one toolchain (uv, ruff, mypy strict, pytest) for every service.
- Direct HTTP gives exact control over streaming, timeouts, cancellation and error classes, and avoids SDK retries stacking on ours. We own the translation code and test it.
- If profiling ever shows Python CPU as the bottleneck, the stateless gateway scales by replicas first; a rewrite is considered only with measurements.
