<div align="center">

# 🍅 Tomato AI Platform

**One OpenAI-compatible gateway that 40 product teams ship on.**
Routing and fallbacks, budgets, caching, guardrails, a prompt registry, evals and tracing, in one place.

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white)
![Next.js](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-control%20plane-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-limits%20%C2%B7%20cache%20%C2%B7%20streams-DC382D?logo=redis&logoColor=white)
![ClickHouse](https://img.shields.io/badge/ClickHouse-traces-FFCC01?logo=clickhouse&logoColor=black)
![Tests](https://img.shields.io/badge/tests-1046%20passing-2EA44F)

</div>

<!-- Screenshot: Admin UI dashboard (added from the live site) -->

---

## Why this exists

Tomato has 40 product teams calling 5 LLM providers directly, and it shows:

| The pain | What the platform does about it |
|---|---|
| 💸 **The bill is unpredictable** | Every call goes through one gateway that holds the provider keys. Each team has a ₹ and token budget, every key a requests-per-minute limit, and the dashboard shows spend by team. |
| 🔥 **One outage took support down for 3 hours** | Routes pick the cheapest, fastest or best model. Failed calls are retried, then moved to another provider. A circuit breaker shared by every replica stops traffic to a provider that is down. |
| 🤷 **Nobody knows which prompt is live** | A prompt registry: versions that never change, a `production` label you move with one click (no deploy), and an audit log of every move. |
| 📞 **Phone numbers leak into logs** | Phone numbers, emails, Aadhaar and PAN are replaced with placeholders **before** the provider, the cache, the traces and the logs ever see them. |

Teams change nothing but the base URL and key:

```python
from openai import OpenAI

client = OpenAI(base_url="https://<your-host>/v1", api_key="tmt_live_...")
reply = client.chat.completions.create(
    model="auto",  # the team's routing policy decides
    messages=[{"role": "user", "content": "Where is my order?"}],
    stream=True,
)
```

---

## What's inside

<table>
<tr>
<td width="50%" valign="top">

### ⚡ Gateway
OpenAI-compatible `/v1/chat/completions` with streaming (SSE) and tool calls across OpenAI, Anthropic and Gemini, behind per-team API keys.

### 🛡️ Resilience
Per-route `cheapest` / `fastest` / `best_quality` policies, retries with backoff, fallback on 429, 5xx and timeouts, and a Redis circuit breaker. The `X-Tomato-Chaos` header proves it.

### 💰 Budgets and limits
₹ and token budgets reserved **before** each call and settled after it, so concurrent requests can't overspend. Clear 429s that say why and when to retry.

### 🧠 Response cache
Repeated questions, also when slightly reworded, are answered instantly and for free: strictly per team, with a similarity threshold, a TTL and a hit-rate metric.

</td>
<td width="50%" valign="top">

### 🔒 Guardrails
PII redaction (never restored), a blocked-topics policy, and JSON-schema answers checked with one automatic repair.

### 📝 Prompts and evals
Versioned prompts with variables, eval datasets, and runs comparing v1 against v2 across models on accuracy, latency and ₹. Promote the winner without a deploy.

### 🔭 Observability
One trace per request (route, provider, tokens, ₹, latency, cache, fallback), written asynchronously, plus a dashboard with p50/p95, error rate and spend by team.

### 🤖 Refund agent
A real tool-using agent over a mock orders database. Every LLM call goes through the gateway, and the money rules live in code, not in the prompt.

</td>
</tr>
</table>

Plus an **Admin UI**, a **load test** for gateway overhead and **shadow traffic** that compares a candidate model against production on real requests.

<!-- Screenshot: eval report (v1 vs v2 across two models) -->
<!-- Screenshot: agent chat with its session view -->

---

## Feature status

| | Requirement | Status |
|---|---|---|
| M1 | Gateway: streaming, tool calls, 2+ providers, per-team keys | ✅ Built and tested |
| M2 | Routing policies, fallback, retries, backoff, circuit breaker, chaos header | ✅ Built and tested |
| M3 | ₹ and token budgets, per-key RPM, clear 429s, provider token counts | ✅ Built and tested |
| M4 | Semantic cache | ✅ Exact and embedding-based match, per team, with threshold, TTL and hit rate per route. Look-alike questions ("order 4521" / "order 4512") are never mixed up: [how](docs/adr/0006-telling-words-gate-the-meaning-match.md) |
| M5 | PII redaction, blocked topics, JSON-schema validation with one repair | ✅ Built and tested |
| M6 | Prompt registry, eval datasets, v1 vs v2 × 2 models, promote without deploy | ✅ Built and tested |
| M7 | Trace per request, dashboard with p50/p95, error rate, spend by team | ✅ Built and tested |
| M8 | Refund agent with tools through the gateway, traces visible | ✅ Built and tested |
| G1 | Admin UI for teams, keys, budgets and policies | ✅ Built and tested |
| G2 | Load test, 50 streams, gateway overhead | ✅ Built; under 50 ms for 50 users at a normal pace, not yet for 50 non-stop streams; server run pending |
| G3 | Shadow traffic with a comparison report | ✅ Built and tested |

Every item, with commands and API calls, is in the **[full guide](docs/GUIDE.md)**.

---

## How it fits together

```mermaid
flowchart LR
    T[Product teams<br/>OpenAI SDK] --> PX[Caddy]
    AG[Refund agent] --> PX
    UI[Admin UI] --> PX
    PX -->|/v1| GW[Gateway replicas]
    PX -->|/api| CP[Control plane]
    GW --> RS[(Redis state:<br/>config, limits, budgets,<br/>breaker, streams)]
    GW --> RC[(Redis cache)]
    GW --> P[LLM providers]
    CP --> PG[(Postgres)]
    CP -->|config projection| RS
    CP --> CH[(ClickHouse)]
    RS -. trace stream .-> TW[Trace worker] --> CH
    RS -. eval stream .-> EW[Eval worker] -->|through the gateway| GW
    RS -. shadow stream .-> SW[Shadow worker] -->|through the gateway| GW
```

**The one rule behind the design:** the gateway's hot path touches only Redis and the providers, never Postgres or ClickHouse. The hot path ends at the last byte sent to the client. Budget settlement, the cache write, the trace and the shadow copy all happen after that, in the background, and may fail without the user ever noticing.

The services, the data model and the trade-offs are in **[ARCHITECTURE.md](ARCHITECTURE.md)**; every component in depth is in [the full design](docs/01_ARCHITECTURE.md).

---

## Try it

### Live demo

- **Live site:** <https://tomato.179.198.193.246.sslip.io>
- **Admin UI login:** username `admin`, password `tomato123`
- **API key:** make your own team and key in one call, as the graders do:

```bash
curl -s -X POST https://tomato.179.198.193.246.sslip.io/api/eval/team \
  -H 'content-type: application/json' -d '{}'
# then: base_url=https://tomato.179.198.193.246.sslip.io/v1  api_key=<the key above>
```

### Run it yourself

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
uv run tomato-control generate-signing-key   # paste the output into .env
# add at least two provider API keys to .env
docker compose --env-file .env -f infra/docker-compose.yml up --build
```

That starts Postgres, two Redis instances, ClickHouse, the control plane, two gateway replicas, the workers, the Admin UI and Caddy on `http://localhost`. Every setting is described in [`.env.example`](.env.example). Running next to an existing Nginx is covered in [the guide](docs/GUIDE.md#on-a-server-that-already-runs-nginx).

With `TOMATO_TEST_HOOKS_ENABLED=true`, the graders' hooks are on: `POST /api/eval/team` returns a fresh team key, and `GET /api/eval/providers` lists the provider names the chaos header accepts.

---

## Proof that it works

- **1046 automated tests**, run against a real Postgres, Redis and the ClickHouse engine. Every business rule has a test.
- **84 of 84 live checks** with every service running: the graders' contract on two gateway replicas, prompts and promote, an eval run, the agent through a provider outage, the dashboard, every Admin UI screen, shadow traffic and a load run.
- **No phone number, email, Aadhaar or PAN** found in any service log during that run.
- `ruff` and `mypy --strict` are clean, and the Admin UI passes lint, typecheck and build.

### Load test: gateway overhead

The gateway measures its own overhead (`gateway_overhead_seconds`): time to the first byte minus the time spent waiting on providers. `tools/loadtest/stream_load.py` drives N streaming clients against mock providers that answer after a fixed 200 ms.

**Local run, not production numbers:** Windows 11, 12 logical CPUs, two gateway processes, a single-threaded Python stand-in for Redis.

| Load on two gateways | Throughput | Errors | Overhead p50 | p95 | p99 |
|---|---|---|---|---|---|
| **50 users, about 1 s between questions** | 37 req/s | 0 | 8.8 ms | **19.8 ms** | 31.8 ms |
| **60 users reading 200-word answers** (about 50 streams open at once) | 6.4 req/s | 0 | 8.6 ms | **28.2 ms** | 47.7 ms |
| 1 stream, no pause | 4.5 req/s | 0 | 7.2 ms | 13.0 ms | 16.6 ms |
| 10 streams, no pause | 40 req/s | 0 | 26 ms | 49.1 ms | 81 ms |
| 25 streams, no pause | 80 req/s | 0 | 55 ms | 197 ms | 245 ms |
| 50 streams, no pause | 117 req/s | 0 | 91 ms | **249 ms** | 844 ms |

**The 50 ms target is met for 50 users at a normal pace, and missed here for 50 clients that never pause**, which ask for about 250 requests a second. There the stand-in Redis is close to its limit, so the real figure comes from the server: `bash infra/loadtest.sh` measures it on a temporary copy with fake providers. The load test also found and fixed two faults: a slow connection pool and lost traces. Details and the profile are in [the guide](docs/GUIDE.md#load-test-gateway-overhead).

---

## Tech stack

| Layer | Choice |
|---|---|
| Backend | Python 3.13, FastAPI, Pydantic v2, httpx, SQLAlchemy + Alembic |
| Stores | PostgreSQL (source of truth), Redis (limits, budgets, breaker, cache, streams), ClickHouse (traces and analytics) |
| Frontend | Next.js 16, React 19, TypeScript (strict), Tailwind CSS, Recharts |
| Running it | Docker Compose, Caddy, GitHub Actions |
| Quality | pytest, ruff, mypy `--strict`, ESLint, Prettier |

---

## Repository layout

```text
services/gateway/        the data plane: OpenAI-compatible API, routing, limits, cache, guardrails
services/control_plane/  teams, keys, budgets, routes, prompts, evals, dashboard API, migrations
services/workers/        trace and shadow workers (Redis streams -> ClickHouse)
services/mock_provider/  fake OpenAI and Anthropic APIs for tests (never deployed)
libs/tomato_common/      code shared by the services
apps/refund_agent/       the reference agent with its own orders database
apps/admin-ui/           the Admin UI
infra/                   Docker Compose, Dockerfiles, Caddy, Nginx example, schemas, seeds
tools/loadtest/          load tests: gateway overhead, pages and read APIs
docs/                    problem statement, architecture, plans, guide, decisions
```

---

## Documentation

| | |
|---|---|
| 📘 [Full guide](docs/GUIDE.md) | Every feature with commands, API calls and results |
| 🏗️ [ARCHITECTURE.md](ARCHITECTURE.md) | Diagram, request path, data model, trade-offs |
| 🔬 [Full design](docs/01_ARCHITECTURE.md) | Every component in depth, security, scaling, failure modes |
| 🗺️ [Implementation plan](docs/02_IMPLEMENTATION_PLAN.md) | Phases, status, edge-case test catalogue |
| 🧰 [Tech stack](docs/03_TECH_STACK.md) | Every tool and what it owns |
| 📏 [Coding guidelines](docs/04_CODING_GUIDELINES.md) | The rules all code follows |
| 🧭 [Decision records](docs/adr/) | Why the key choices were made |
| ❓ [Open questions](docs/OPEN_QUESTIONS.md) | What still needs real keys or infrastructure, with the steps |
| 🎬 [Demo script](docs/DEMO_SCRIPT.md) | A 10-minute walkthrough |

---

## Known limitations

- The cache prefers a miss to a wrong answer: a question reworded with other key words ("delete" for "remove") asks the provider again.
- Blocked topics are matched as words and phrases. Matching them by meaning was measured and left out: it refused normal questions ([result](docs/M5_PLAN.md)).
- On one local Windows process the load target is met at 1 stream but not at 50; the rerun on Linux with real Redis and more replicas is pending.
- Admin users and roles are simplified to one admin login (username and password) that unlocks one admin token. The outbox relay, Grafana dashboards, A/B routing and the MCP server are not built.

The full list, with what happens instead, is in [the guide](docs/GUIDE.md#known-limitations).
