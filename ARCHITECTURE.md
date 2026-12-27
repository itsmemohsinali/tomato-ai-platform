# Architecture

How the Tomato AI Platform is put together, as built: the services, the path of one request, the data model and the trade-offs. The full design, with every component in depth, failure modes and security, is in [docs/01_ARCHITECTURE.md](docs/01_ARCHITECTURE.md).

---

## 1. The big picture

```mermaid
flowchart LR
    subgraph Clients
        T[40 product teams<br/>OpenAI SDK]
        AG[Refund agent]
        UI[Admin UI<br/>Next.js]
    end

    PX[Caddy<br/>TLS, routing, no SSE buffering]

    subgraph DataPlane[Data plane: the hot path]
        GW[Gateway replicas<br/>FastAPI, stateless]
    end

    subgraph ControlPlane[Control plane]
        CP[Control plane API<br/>FastAPI]
    end

    subgraph Workers[Async workers]
        TW[Trace worker]
        EW[Eval worker]
        SW[Shadow worker]
    end

    subgraph Stores
        RS[(Redis state<br/>noeviction)]
        RC[(Redis cache<br/>allkeys-lru)]
        PG[(Postgres<br/>source of truth)]
        CH[(ClickHouse<br/>traces + analytics)]
    end

    subgraph Providers[LLM providers]
        P1[OpenAI]
        P2[Anthropic]
        P3[Gemini]
    end

    T --> PX
    AG --> PX
    UI --> PX
    PX -->|/v1/*| GW
    PX -->|/api/*| CP
    PX -->|/| UI

    GW --> RS
    GW --> RC
    GW --> P1 & P2 & P3
    GW -. trace + shadow events .-> RS

    CP --> PG
    CP -->|config projection + pub/sub| RS
    CP --> CH

    RS -. stream:traces .-> TW --> CH
    RS -. stream:eval .-> EW -->|through the gateway| GW
    RS -. stream:shadow .-> SW -->|through the gateway| GW
    SW --> CH
```

| Service | Owns | Never does |
|---|---|---|
| **Gateway** | OpenAI-compatible API, key check, prompt rendering, guardrails, cache, limits and budgets, routing, retries, fallback, circuit breaker, streaming, cost | Query Postgres or ClickHouse; hold durable state in memory |
| **Control plane** | Teams, keys, budgets, routes, catalog, prompts, datasets, eval runs, audit log, dashboard queries, graders' test hooks | Sit on the request path |
| **Trace worker** | Read the trace stream, batch-insert into ClickHouse, acknowledge after the insert | Call providers |
| **Eval worker** | Answer eval jobs **through the gateway**, score them, store each result once | Call providers directly |
| **Shadow worker** | Replay sampled traffic on a candidate model **through the gateway**, store the comparison | Affect the user's answer |
| **Refund agent** | Chat with a customer, call its tools over its own orders database, LLM calls only via the gateway | Hold provider keys |
| **Admin UI** | Screens for everything above; talks only to the control plane | Show the admin token to page scripts |

---

## 2. One request, step by step

| # | Step | Where |
|---|---|---|
| 1 | TLS, route `/v1/*` to a gateway replica | Caddy |
| 2 | Parse and validate the OpenAI-format body | Gateway |
| 3 | Verify the team key (Ed25519 JWT, public key in memory) | Gateway |
| 4 | Team config from the in-process cache (pushed from Redis) | Gateway |
| 5 | Render a registry prompt if `X-Tomato-Prompt` is sent | Gateway |
| 6 | Redact PII, check blocked topics (a refusal costs nothing) | Gateway |
| 7 | **One pipelined Redis round trip:** revocation, RPM, budget reservation, breaker states, cache lookup. Only when an answer to the same telling words exists, the question is embedded and compared | Redis, embedding server |
| 8 | Pick candidates from the route policy, minus open breakers and chaos-failed providers | Gateway |
| 9 | Call the provider, retry or fall back, stream chunks as they arrive | Gateway ↔ provider |
| 10 | **Last byte sent. The hot path ends here.** | |
| 11 | Background: settle the budget, record breaker and latency stats, write the cache, add the trace event and the shadow copy | Redis |

**The one rule:** the hot path touches only Redis and the providers. Postgres and ClickHouse can be down and requests keep flowing. Everything in step 11 has a timeout and may fail without the user noticing.

---

## 3. Data model

### Postgres: the source of truth (control plane)

Normalised, with foreign keys, `NOT NULL` where required, `CHECK` constraints for enums and non-negative money, and indexes only for real query patterns. Migrations with Alembic, every one reversible (`0001`–`0008`).

| Table | What it holds |
|---|---|
| `organizations` | The tenant root |
| `teams` | One row per product team |
| `api_keys` | Key metadata: id (= the JWT's `jti`), last 4 characters, RPM limit, revoked time. **Never the key itself** |
| `budgets` | Monthly ₹ and/or token limit per team (IST calendar month), strict or soft |
| `route_policies` | A team's named routes: strategy, candidate deployments, timeouts, cache and guardrail settings, shadow candidate and sample rate |
| `blocked_topics` | A team's refused topics |
| `providers` | `openai`, `anthropic`, `gemini`: adapter and base URL; the name is what the chaos header accepts |
| `deployments` | A model at a provider: tier, context window, prices (USD per million tokens), quality score |
| `fx_rates` | USD → INR rate used to price calls in micro-rupees |
| `prompts`, `prompt_versions`, `prompt_labels` | Prompts, their **immutable** versions (a database trigger refuses updates) and movable labels such as `production` |
| `datasets`, `dataset_items` | Eval datasets, batch-inserted from JSONL |
| `eval_runs`, `eval_variants`, `eval_results` | Runs of versions × deployments; **one result per (run, item, variant)**, enforced by a unique key |
| `audit_log` | Every admin change, written in the same transaction as the change |

The refund agent has **its own database** (`orders`): `customers`, `orders`, `order_items`, `refunds` (unique idempotency key), `escalations`, `agent_sessions`, `agent_messages`.

### Redis: two instances, split by eviction policy

| Instance | Policy | Holds |
|---|---|---|
| `redis-state` | `noeviction`, persisted | Config projection, revocations, RPM counters, budgets and reservations, breaker state, latency stats, the trace, eval and shadow streams |
| `redis-cache` | `allkeys-lru`, not persisted | Cached answers, with the vector of the question each one answers |

Losing a cache entry costs one provider call; silently evicting a budget counter is a money bug. Every per-team key carries the hash tag `{team}`, so the preflight Lua script touches one slot and stays atomic once Redis is sharded by team.

### ClickHouse: traces and analytics

| Table | Engine | What it holds |
|---|---|---|
| `traces` | `ReplacingMergeTree`, partitioned by month, TTL 400 days | One row per request: team, route, prompt version, session, provider and model, every attempt, tokens, ₹, latency, time to first token, cache result, fallback, PII counts (never values), blocked topic, JSON check result |
| `traces_minute` (fed by `traces_minute_mv`) | `AggregatingMergeTree` | Per minute × team × route × model: requests, errors, fallbacks, tokens, ₹, cache hits and savings, latency quantile states. The dashboard reads this, so a 30-day view reads thousands of rows, not millions |
| `shadow_results` | `ReplacingMergeTree`, TTL 30 days | Production vs candidate answers (redacted, cut to 4,000 characters), latency, cost, agreement |

Money is an **integer number of micro-rupees** everywhere: Postgres, Redis, ClickHouse and every API.

---

## 4. Trade-offs

| Decision | Why | What it costs |
|---|---|---|
| **Python + FastAPI** for every service ([ADR-0001](docs/adr/0001-python-fastapi-stack.md)) | One language for gateway, workers, evals and agent; the hot path is I/O-bound | More CPU per request than Go; scale by replicas |
| **Two Redis instances** ([ADR-0002](docs/adr/0002-two-redis-instances.md)) | Money state must never be evicted; the cache must be | One more service to run |
| **Vectors in Redis, not pgvector** ([ADR-0003](docs/adr/0003-vectors-in-redis-not-pgvector.md)) | Keeps Postgres off the hot path; the cache lives in one place | Cached answers are lost on a restart |
| **Circuit breaker in Redis Lua** ([ADR-0004](docs/adr/0004-circuit-breaker-in-redis.md)) | Every replica sees the same state; a TTL key makes "half-open" happen with no timer | One Redis call per outcome, done after the answer |
| **Budgets: reserve, then settle** ([ADR-0005](docs/adr/0005-budget-reservations-in-redis.md)) | Parallel requests cannot overspend; crashed replicas' reservations expire by themselves | A refused request near the limit may have fitted after all |
| **PII placeholders never restored** ([ADR-0007](docs/adr/0007-pii-placeholders-are-never-restored.md)) | Real values never leave the gateway, not even in answers | "Repeat my phone number" returns `[PHONE_1]` |
| **Async traces through a Redis stream** | A slow or down ClickHouse never delays a user | A trace can be lost if Redis is down at that moment (counted) |
| **Eval and shadow calls go through the gateway** | Traced, costed and limited like real traffic, on the same code | They use the gateway's capacity and the team's budget |
| **Streamed JSON checked before it is sent** | The client never receives a broken JSON answer in pieces | No word-by-word streaming for JSON requests |
| **A meaning match needs the same telling words** ([ADR-0006](docs/adr/0006-telling-words-gate-the-meaning-match.md)) | Measured: similarity alone scores look-alikes above true rewordings. 0 of 133 look-alikes served | A question reworded with other key words misses |
| **One admin token** instead of users and roles | Fits the time available; kept in an httpOnly cookie, never in page scripts | No per-person audit or roles yet |

### What breaks first at 10x

1. **Provider rate limits on our shared accounts.** Fix: several keys per provider, more providers per tier, a higher cache hit rate.
2. **The single Redis-state node.** Fix: Redis Cluster sharded by team (keys are already hash-tagged), budget leasing for very busy teams.
3. **Gateway CPU.** Fix: more replicas; the gateway is stateless.

Postgres is not on the list: it is off the hot path.

---

## 5. Not built yet

- **Blocked topics by meaning**: measured and left out, because it refused normal questions. Topics are matched as words and phrases.
- **Admin users and roles**, the **outbox relay**, **Grafana** dashboards, **A/B routing**, the **MCP server**.

The reasons and the steps to close each one are in [docs/OPEN_QUESTIONS.md](docs/OPEN_QUESTIONS.md) and [docs/FINAL_DAY_PLAN.md](docs/FINAL_DAY_PLAN.md) §6.
