# 03 — Tech Stack

Every tool below is chosen for one job. The **"Owns / Never"** split is binding: if a task belongs to Redis, it is done in Redis, not in a Python loop; if it belongs to Postgres, Python does not re-implement it.

Versions: use the **latest stable release at project start**, pinned in lockfiles (`uv.lock`, `pnpm-lock.yaml`) and Docker image digests. Minimums are listed only where a feature depends on them.

---

## 1. Stack at a glance

| Layer | Choice | Minimum version / note |
|---|---|---|
| Language (backend) | **Python** | 3.13 |
| Web framework | **FastAPI** on **Uvicorn** (uvloop + httptools) | Pydantic v2 |
| HTTP client (to providers) | **httpx** (async, aiohttp transport) | |
| JSON | **orjson** | |
| Control-plane DB | **PostgreSQL** | 17 |
| ORM / migrations | **SQLAlchemy 2.0 (async)** + **asyncpg** + **Alembic** | |
| Limits, budgets, breakers, queues, config projection | **Redis** (`redis-state`) | 8.x (needs `HEXPIRE`, ≥ 7.4) |
| Exact + semantic cache | **Redis** (`redis-cache`) ; vectors from Text Embeddings Inference (`multilingual-e5-small`) | 8.x |
| Trace store / analytics | **ClickHouse** | 24.x+ |
| Embeddings | **Text Embeddings Inference (TEI)** + `intfloat/multilingual-e5-small` | own container |
| Queue | **Redis Streams** with consumer groups | same `redis-state` |
| Admin UI | **Next.js** (App Router) + **TypeScript** + **Tailwind CSS** + **shadcn/ui** + **TanStack Query** + **Recharts** | |
| Reference agent | Python **FastAPI** + official **OpenAI Python SDK** (pointed at our gateway) + small HTML chat page | |
| MCP server | Official **MCP Python SDK** | |
| Reverse proxy / TLS | **Caddy** | automatic HTTPS |
| Metrics | **Prometheus** + **Grafana** (provisioned dashboards) | |
| Logging | **structlog** (JSON) | |
| Auth | **PyJWT[crypto]** (EdDSA / Ed25519), **argon2-cffi** | |
| JSON Schema validation | **jsonschema** (Draft 2020-12), validators compiled + cached | |
| Token estimation | length-based estimate (~4 characters per token) | used only to rank routes and reserve budget; billing always uses provider `usage`. tiktoken was dropped: it is OpenAI-specific and downloads its encoding files at runtime |
| IDs | **uuid-utils** (UUIDv7) | time-ordered IDs for Postgres keys and trace IDs |
| Keyword matching | **pyahocorasick** | blocked-topic phrases |
| Vector math (topic exemplars) | **NumPy** | |
| LLM providers | **OpenAI**, **Anthropic**, **Google Gemini** (OpenAI-compatible endpoint) | ≥ 2 required; 3 gives real fallback depth |
| Containers | **Docker** + **Docker Compose** | non-root, slim images |
| CI/CD | **GitHub Actions** → GHCR images → deploy | |
| Load testing | **k6** | 50 concurrent streams |
| API contract tests | **Postman collection** run by **Postman CLI** in CI | mirrors the graders' calls |
| Python tooling | **uv** (deps/workspace), **ruff** (lint + format), **mypy** (strict), **pytest**, **pytest-asyncio**, **respx**, **hypothesis**, **testcontainers**, **time-machine** | |
| Frontend tooling | **pnpm**, **ESLint**, **Prettier**, **Vitest**, **Playwright** | |
| Security tooling | **pip-audit**, **Trivy**, **Dependabot**, **gitleaks** | |

---

## 2. Responsibility boundaries ("what goes where")

This table answers "where should this logic live?" before any code is written.

| Concern | Lives in | Why there | Never in |
|---|---|---|---|
| Per-key RPM limiting | Redis Lua (GCRA) | atomic across replicas, O(1) | Python dict / in-process counters |
| Budget check + reservation | Redis Lua | atomic check-and-reserve under concurrency | Python read-then-write (race) |
| Expiring reservations | Redis `HEXPIRE` | self-healing on crash, zero code | Python sweeper loop / cron |
| Circuit breaker state | Redis (keys with TTL + Lua) | shared across replicas; TTL = cooldown | per-process breaker objects, timers |
| Cache entries + TTL | `redis-cache` with key expiry | native TTL + LRU eviction | Python cleanup jobs |
| Finding a reworded question (cache) | Redis key over the question's telling words, then one comparison with its vector | at most one candidate, so there is nothing to search ([ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md)) | Python looping over vectors |
| Token revocation | Redis key with TTL | instant, self-expiring | DB lookup on every request |
| Queues (traces, evals, shadow) | Redis Streams + consumer groups | durable, at-least-once, blocking reads, claims | Python `asyncio.Queue` / in-memory buffers / sleep-polling |
| Config change fan-out | Redis pub/sub | push invalidation to all replicas | gateways polling Postgres |
| Source of truth (teams, keys, policies, prompts, evals) | Postgres | relational integrity, transactions, constraints | Redis as primary store |
| Integrity rules (uniqueness, FK, non-negative money) | Postgres constraints | enforced for every writer | only Python validation |
| Aggregations for the admin UI (counts, sums, groupings) | Postgres `GROUP BY` / ClickHouse | the database does it in one query | Python loops over fetched rows |
| p50/p95, spend by team, rollups | ClickHouse materialized views | columnar, `quantilesState` | Python computing percentiles |
| Trace retention | ClickHouse `TTL` | automatic | Python delete jobs |
| Embedding computation | TEI container | dedicated CPU, Rust, batching | gateway process (would steal hot-path CPU) |
| TLS, HTTP/2 to clients, compression of JSON APIs, body size cap, routing by path | Caddy | proven edge features | app code |
| Request orchestration, translation, guardrails, routing decisions, streaming | Python gateway | business logic | Lua scripts (keep Lua to atomic state changes only) |
| Scheduled jobs (FX refresh, budget reconciliation, exemplar generation) | Worker process triggered by a Redis-stream job or a single scheduler entry | one place, observable | ad-hoc `while True: sleep()` loops in API services |
| Metrics storage + alerting | Prometheus | pull model, alert rules | custom metric stores |

**Rule of thumb:** Python services handle *requests and decisions*; Redis handles *counters, expiry, queues and fast lookups*; Postgres handles *truth*; ClickHouse handles *history and analytics*. Long-running or timer-driven work in Python API processes is a design smell — find the store-native mechanism first.

---

## 3. Component details

### 3.1 Python 3.13 + FastAPI + Uvicorn

- **Why:** fast to build, excellent async I/O for a network-bound proxy, Pydantic v2 validation is compiled (Rust) and cheap, the whole team (and graders) can read it. The gateway is I/O-bound; Python's CPU cost per request is small compared to provider latency, and the 50 ms overhead target leaves wide margin.
- **How it is run:** `uvicorn --loop uvloop --http httptools`, one worker process per container, scaled by container replicas (simpler, better isolation, and the orchestrator sees each process).
- **Rules:** no blocking calls in async code; CPU-heavy work (none expected on the hot path) goes to a worker or a different service.

### 3.2 httpx

- One `AsyncClient` per provider per process, created at startup, closed at shutdown.
- The aiohttp transport (`httpx-aiohttp`) carries the calls: httpx's own pool checks every open connection on every call, which cost a third of the gateway's CPU at 50 streams. `Limits(max_connections)` per provider; explicit `Timeout(connect, read, write)`, where connect includes the wait for a free connection.
- We do **not** use provider SDKs inside the gateway: direct HTTP gives exact control over streaming, timeouts, cancellation and error classification, and avoids SDK retry logic stacking on ours.

### 3.3 PostgreSQL 17 + SQLAlchemy 2.0 + Alembic

- Control plane, eval results, refund agent's mock orders DB (separate database, same server in dev).
- SQLAlchemy 2.0 typed ORM (`Mapped[...]`), async sessions, relationships declared `lazy="raise"` so accidental lazy loads (N+1) fail loudly in development and tests.
- Alembic for every schema change; no `create_all()` outside tests.
- `pgcrypto`/`citext` extensions as needed. No pgvector — vectors live in `redis-cache` (cache) and TEI produces them.

### 3.4 Redis 8 — two instances

| | `redis-state` | `redis-cache` |
|---|---|---|
| `maxmemory-policy` | `noeviction` | `allkeys-lru` |
| Persistence | AOF `everysec` | off |
| Contents | limits, budgets, reservations, breakers, revocations, config projection, streams, pub/sub | exact and semantic cache entries |
| Failure impact | degraded limits/budgets (see architecture §9) | cache misses only |

- Client: `redis-py` asyncio with `hiredis` parser, connection pool per process.
- All multi-step atomic logic in **Lua scripts** loaded once (`SCRIPT LOAD` / `EVALSHA`), version-controlled in `services/gateway/.../redis_scripts/*.lua`, each with tests.
- Pipelining for independent commands; `KEYS` is forbidden (use `SCAN` in admin tooling only).
- Managed equivalents in production: any Redis 8–compatible managed service that supports the Query Engine (for `redis-cache`) and `HEXPIRE` (for `redis-state`).

### 3.5 ClickHouse

- Trace store + dashboard rollups (materialized views, `AggregatingMergeTree`), shadow results, A/B feedback.
- Client: `clickhouse-connect` (async), inserts in batches only (≥ 1 000 rows or 1 s).
- Why not Postgres for traces: high-volume append-only events with percentile queries are what columnar stores are built for; keeping them out of Postgres also keeps the control plane fast.

### 3.6 Text Embeddings Inference (TEI)

- Hugging Face's Rust embedding server, CPU image in dev, GPU image optional in prod.
- Model `intfloat/multilingual-e5-small`: 384-dim, multilingual (Hindi + English), small and fast. Queries are prefixed `query: ` as the model requires.
- Called by the gateway (cache + topic check), the control plane (topic exemplars), and the shadow worker (output similarity).

### 3.7 LLM providers

| Name (chaos header value) | Adapter | Why |
|---|---|---|
| `openai` | OpenAI-compatible | reference format, strong tool calling |
| `anthropic` | Anthropic (translated) | proves real translation (different wire format), strong quality tier |
| `gemini` | OpenAI-compatible endpoint | low cost tier, third fallback path |

Deployments (exact model ids) are **data in the model catalog**, seeded per tier (`small`, `large`) at build time with the then-current models and prices — not hard-coded.

Fake providers for tests, load tests and local runs live in a separate dev-only service (`services/mock_provider`): it speaks the OpenAI and Anthropic wire formats and takes programmed failures (5xx, 429 with `Retry-After`, hangs, slow first chunk, mid-stream drops). It runs only under the compose test overlay (`infra/docker-compose.test.yml`), where the catalog seed points the real provider names at it; it is never part of a production image, so no runtime flag is needed.

### 3.8 Admin UI — Next.js + TypeScript

- App Router, server components for data pages, client components for interactive editors and charts.
- Auth: access JWT kept in memory (not `localStorage`), refresh via `HttpOnly` cookie; all data from the control plane API.
- shadcn/ui + Tailwind for a consistent, accessible design; Recharts for dashboards; TanStack Query for caching and request de-duplication.

### 3.9 Caddy

- Automatic TLS, HTTP/2 + HTTP/3 to clients, path routing (`/v1/*` → gateway, `/api/*` → control plane, `/` → UI, `/agent/*` → refund agent).
- **SSE-safe config:** `flush_interval -1` on the gateway route, no response compression on `/v1/*` (compression buffers streams), gzip/zstd only on UI and `/api`.
- Request body size limits, security headers for UI/API.

### 3.10 Observability

- **Prometheus** scrapes `/metrics` from each service on an internal port. Key metrics: `gateway_request_duration_seconds`, `gateway_overhead_seconds`, `provider_request_duration_seconds{provider}`, `provider_errors_total{provider,class}`, `circuit_state{provider}`, `cache_requests_total{layer,result}`, `stream_lag{stream}`, `trace_events_dropped_total`, `budget_rejections_total`.
- **Grafana** dashboards and alert rules provisioned from the repo (`infra/grafana`).
- **structlog** JSON logs with `trace_id`, `team`, `route` bound per request; PII redaction processor on every log record.

### 3.11 Testing and quality tools

| Tool | Use |
|---|---|
| pytest + pytest-asyncio | all Python tests |
| respx | mock provider HTTP (incl. streaming bodies, timeouts, 429/5xx) |
| testcontainers | real Postgres, Redis 8, ClickHouse in integration tests |
| hypothesis | property tests: PII patterns, money math, GCRA, SSE framing |
| time-machine | deterministic time for TTL / window / breaker tests |
| Postman CLI | contract test collection mirroring the graders' hooks, run in CI against the compose stack |
| k6 | load test (G2) |
| Vitest / Playwright | UI unit + end-to-end |
| ruff, mypy --strict | lint, format, typing gates |

### 3.12 Deployment

- **Local / CI:** `docker compose up` brings the full stack (gateway ×2, control plane, workers, admin UI, refund agent, MCP server, TEI, Postgres, Redis ×2, ClickHouse, Prometheus, Grafana, Caddy).
- **Live demo:** one cloud VM (4 vCPU / 16 GB is comfortable) running the same compose file with production env, behind a domain with Caddy TLS. Images built by GitHub Actions, pushed to GHCR, pulled by tag on deploy.
- **Production path (documented, not built for the demo):** the same images on Kubernetes (or ECS) with managed Postgres, managed Redis, ClickHouse Cloud; gateway behind a cloud load balancer with HPA on CPU and concurrent streams.

---

## 4. What we deliberately did **not** choose

| Rejected | Reason |
|---|---|
| LiteLLM / other gateway libraries for the core | the gateway **is** the assignment; we need exact control of fallback, breaker and streaming semantics |
| Go for the gateway | faster runtime, but Python meets the 50 ms overhead target with margin and keeps one backend language |
| pgvector / Qdrant for the semantic cache | cache entries need TTL + LRU eviction and sub-ms lookup next to the exact cache; Redis 8 does all three natively. A separate vector DB adds a service without solving a problem we have |
| Kafka | Redis Streams covers our throughput with consumer groups and claims; Kafka adds heavy ops for no measured need. Revisit past ~50k events/s |
| Celery | Redis Streams consumer groups already give us durable jobs; one queue mechanism for traces, evals and shadow keeps the system simple |
| Jinja for prompt templates | template execution risk (SSTI); plain `{{var}}` substitution is enough |
| Storing API keys (hashed) and looking them up per request | the brief asks for stateless JWT; signature verification needs no I/O |
| OpenSearch for traces | ClickHouse is cheaper and faster for numeric aggregation and percentiles |
