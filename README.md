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
![Tests](https://img.shields.io/badge/tests-1100%20passing-2EA44F)

</div>

![Admin UI dashboard: requests, error rate, spend, latency and spend by team](docs/images/dashboard.png)

*The live Admin UI. Its teams and traffic are sample data (`tomato-control seed-demo`), not real customer requests.*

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

**One request, step by step.** OpenAI failed with a 503, so Anthropic answered, and the trace shows both attempts:

![Trace detail: the first provider failed, the second one answered](docs/images/trace.png)

**One team's settings.** Keys, budget, blocked topics and routes, without a deploy:

![Team page: API keys, monthly budget, blocked topics and routes](docs/images/team.png)

*Both screenshots show sample data.*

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
| M8 | Refund agent with tools through the gateway, traces visible | ✅ Live, answering with real Gemini |
| G1 | Admin UI for teams, keys, budgets and policies | ✅ Built and tested |
| G2 | Load test, 50 streams, gateway overhead | ✅ Met on the server: p95 35 ms at 50 streams |
| G3 | Shadow traffic with a comparison report | ✅ Built and tested |
| Bonus | MCP server over the platform (7 read-only tools) | ✅ Live: [connect to it](#live-demo) |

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

- **Postman:** import [`tomato.postman_collection.json`](tools/postman/tomato.postman_collection.json) and run it. It makes its own key and checks chat, streaming, tools, cache, fallback and limits.
- **Refund agent:** open **Agent chat** in the Admin UI, pick a customer and ask about an order. Try CUST-02 and "Where is my order TMT-2007?".
- **MCP server:** ask "which team spent the most yesterday?" from an AI app. The token below is a public demo token: it only reads this demo's reports and can't change anything.

```bash
claude mcp add --transport http tomato https://tomato.179.198.193.246.sslip.io/mcp \
  --header "Authorization: Bearer f0a3ba32abc7af077bafcf22d3ee3934b1436087bf06db6c97b37a476b122d6c"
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

- **1100 automated tests**, run against a real Postgres, Redis and the ClickHouse engine. Every business rule has a test.
- **22 of 22 end-to-end tests** on the deployment server, against the full Docker stack with fake providers and the real embedding model (`bash infra/e2e.sh`).
- **84 of 84 live checks** with every service running: the graders' contract on two gateway replicas, prompts and promote, an eval run, the agent through a provider outage, the dashboard, every Admin UI screen, shadow traffic and a load run.
- **No phone number, email, Aadhaar or PAN** found in any service log during that run.
- `ruff` and `mypy --strict` are clean, and the Admin UI passes lint, typecheck and build.

### Load test: gateway overhead

The gateway measures its own overhead (`gateway_overhead_seconds`): time to the first byte minus the time spent waiting on providers. `tools/loadtest/stream_load.py` drives N streaming clients against mock providers that answer after a fixed 200 ms.

**On the deployment server** (`bash infra/loadtest.sh`, 2026-12-27): 4 CPU cores shared with the live site, two gateway processes, Redis 8, fake providers. **The 50 ms target is met.**

| Load on two gateways | Throughput | Errors | Overhead p50 | p95 | p99 |
|---|---|---|---|---|---|
| 1 stream, no pause | 4.8 req/s | 0 | 3.9 ms | 5.9 ms | 7.6 ms |
| 10 streams, no pause | 47 req/s | 0 | 4.8 ms | 11.6 ms | 33.5 ms |
| 50 streams, 200-word answers | 9.1 req/s | 0 | 5.6 ms | 18.9 ms | 30.0 ms |
| **50 streams, no pause** | 209 req/s | 0 | 10.5 ms | **35.3 ms** | 125 ms |

No trace was lost. The load test also found and fixed two faults: a slow connection pool and lost traces. Details and the profile are in [the guide](docs/GUIDE.md#load-test-gateway-overhead).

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
| 🔌 [MCP server](docs/GUIDE.md#mcp-server-ask-from-an-ai-app) | Ask "which team spent the most yesterday?" from an AI app |
| ❓ [Open questions](docs/OPEN_QUESTIONS.md) | What is still open, and how earlier questions were settled |
| 🎬 [Demo script](docs/DEMO_SCRIPT.md) | A 10-minute walkthrough |

---

## AI usage log

AI tools were allowed for this project, and Claude Code (Anthropic) was used throughout.

| Area | How AI was used |
|---|---|
| Planning | Drafted the architecture, the plan and the decision records from the brief |
| Code | Wrote code for the services, the Admin UI and the infrastructure scripts |
| Tests | Wrote and ran the tests, the load test and the live checks |
| Debugging | Found and fixed faults, such as fallback when a provider account has no credit |
| Documents | Wrote the README, the guide and the other documents |

The author set the requirements and priorities, made the product and design decisions, and ran the deployment and the server tests.

---

## Known limitations

- The cache prefers a miss to a wrong answer: a question reworded with other key words ("delete" for "remove") asks the provider again.
- Blocked topics are matched as words and phrases. Matching them by meaning was measured and left out: it refused normal questions ([result](docs/M5_PLAN.md)).
- The dashboard, teams and traces on the live site are sample data.
- On the live site Gemini answers. The Anthropic key is set, but its account has no credit yet, so a request fails there while Gemini is down. Fallback between providers is covered by the tests.
- The load test, the end-to-end tests and the eval results use fake AI providers. They prove that the platform works, not how good a real model's answers are.
- The load target is met on the Linux server (p95 35 ms at 50 streams), but not with a single gateway process on Windows.
- Admin users and roles are simplified to one admin login (username and password) that unlocks one admin token. The outbox relay, Grafana dashboards and A/B routing are not built.

The full list, with what happens instead, is in [the guide](docs/GUIDE.md#known-limitations).
