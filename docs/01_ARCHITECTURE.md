# 01 — Architecture

This document is the technical design of the Tomato AI Platform. It explains **what each service does, how a request flows, how every requirement (M1–M8, G1–G3, bonus) is solved, and why**. Implementation order lives in `02_IMPLEMENTATION_PLAN.md`; tools in `03_TECH_STACK.md`; rules for writing the code in `04_CODING_GUIDELINES.md`.

---

## 1. Design goals

1. **The hot path is short and touches only Redis and the LLM provider.** No Postgres, no ClickHouse, no Python background work in the request path.
2. **Every component does the job it is best at.** Redis does counters, limits, expiry, queues and cached answers; Postgres is the source of truth; ClickHouse does analytics; Python does request orchestration; a dedicated embedding server does embeddings.
3. **Fail safe, degrade gracefully.** A side system failing (trace store, embedding server, cache) must never fail a user request.
4. **Stateless, horizontally scalable services.** Any gateway replica can serve any request.
5. **Multi-tenant from day one.** Organization → team → key, with isolation enforced on the server.
6. **Correct first, simple second, fast third** — and optimised only where measured.

### Non-goals (explicitly out of scope)

- Building our own LLM or fine-tuning.
- A general workflow/agent framework (the reference agent is an app, not a platform feature).
- Bring-your-own provider keys per team (the platform owns provider keys; noted as future work).

---

## 2. System context

```mermaid
flowchart LR
    subgraph Clients
        A[40 product teams<br/>OpenAI SDK]
        AG[Refund agent<br/>reference app]
        UI[Admin UI<br/>Next.js]
        MCPc[MCP client<br/>e.g. Claude Desktop]
    end

    subgraph Edge
        PX[Caddy reverse proxy<br/>TLS, routing, no SSE buffering]
    end

    subgraph DataPlane[Data plane - hot path]
        GW[Gateway<br/>FastAPI, async]
        EMB[Embedding server<br/>TEI]
    end

    subgraph ControlPlane[Control plane]
        CP[Control plane API<br/>FastAPI]
        MCP[MCP server]
    end

    subgraph Workers[Async workers]
        TW[Trace worker]
        EW[Eval worker]
        SW[Shadow worker]
        OR[Outbox relay]
    end

    subgraph Stores
        RS[(Redis - state<br/>noeviction + AOF)]
        RC[(Redis - cache<br/>allkeys-lru, vectors)]
        PG[(Postgres<br/>source of truth)]
        CH[(ClickHouse<br/>traces + analytics)]
    end

    subgraph Providers[LLM providers]
        P1[OpenAI]
        P2[Anthropic]
        P3[Google Gemini]
    end

    A --> PX
    AG --> PX
    UI --> PX
    MCPc --> MCP
    PX -->|/v1/*| GW
    PX -->|/api/*| CP
    PX -->|/| UI

    GW --> RS
    GW --> RC
    GW --> EMB
    GW --> P1 & P2 & P3
    GW -. XADD traces / shadow .-> RS

    CP --> PG
    CP -->|config projection| RS
    CP --> CH
    MCP --> CH
    MCP -->|GET only| CP

    RS -. XREADGROUP .-> TW --> CH
    RS -. XREADGROUP .-> EW
    RS -. XREADGROUP .-> SW
    EW -->|calls via gateway| GW
    SW -->|calls via gateway| GW
    EW --> PG
    SW --> CH
    OR --> PG
    OR --> RS
```

---

## 3. Services and their responsibilities

| Service | Owns | Must never |
|---|---|---|
| **Gateway** (`services/gateway`) | OpenAI-compatible API, auth verification, guardrails, cache lookup, routing, retries/fallback, streaming, cost calculation, emitting trace events | Query Postgres or ClickHouse; run timers/loops; hold durable state in memory |
| **Control plane** (`services/control_plane`) | Orgs, teams, users, keys (JWT issuing), budgets, routing policies, model catalog, prompt registry, datasets, eval run definitions, shadow & A/B configs, admin auth, test hooks, dashboard queries | Sit on the request hot path |
| **Trace worker** (`services/workers`, `trace` entrypoint) | Read the trace stream, batch-insert into ClickHouse, acknowledge | Call providers |
| **Eval worker** (`workers`, `eval` entrypoint) | Run eval jobs (prompt version × model × dataset item) **through the gateway**, score them, store results | Talk to providers directly |
| **Shadow worker** (`workers`, `shadow` entrypoint) | Replay sampled requests to a candidate model through the gateway, compare, store | Affect the user's response |
| **Outbox relay** (`workers`, `outbox` entrypoint) | Guarantee every committed config change reaches Redis | Contain business logic |
| **Embedding server** (TEI container) | Turn text into vectors, fast, on its own CPU | Anything else |
| **Admin UI** (`apps/admin-ui`) | Screens for teams, keys, budgets, policies, prompts, evals, traces, dashboards | Hold secrets; call the gateway with team keys |
| **Refund agent** (`apps/refund-agent`) | Reference app: chat + tools over a mock orders DB, LLM access only via gateway | Hold provider keys |
| **MCP server** (`services/mcp_server`) | Read-only platform questions over MCP ("which team spent most yesterday?") | Write anything |

---

## 4. The request lifecycle (hot path)

### 4.1 Steps

| # | Step | Where | Target cost |
|---|---|---|---|
| 1 | TLS termination, route `/v1/*` to a gateway replica | Caddy | < 1 ms |
| 2 | Parse JSON body (orjson), validate shape (Pydantic v2) | Gateway | < 1 ms |
| 3 | Verify API key JWT signature + claims (Ed25519, public key in memory) | Gateway | < 0.2 ms |
| 4 | Read team config from in-process config cache (pushed from Redis) | Gateway | ~0 |
| 5 | Resolve prompt template if the request references a registry prompt | Gateway | < 0.5 ms |
| 6 | Input guardrails: one-pass PII redaction, blocked-topic keyword check (before the cache key and admission; a refusal costs nothing) | Gateway | < 1 ms |
| 7 | **One Redis round trip** (pipelined, parallel to both Redis instances): revocation check + RPM (GCRA) + budget reservation (Lua) + breaker states + cache lookup (exact entry and meaning candidate in one `MGET`) | Redis | 1–2 ms |
| 8 | *(only on an exact miss with a meaning candidate)* embed the last user message and compare it with the candidate's vector | TEI | 5–30 ms |
| 9 | Pick candidate list from policy, minus open breakers, minus chaos-failed providers | Gateway | ~0 |
| 10 | Call provider; on retryable failure retry/backoff/fallback; stream chunks to client as they arrive | Gateway ↔ provider | provider time |
| 11 | Response sent to the client. **Hot path ends here.** | | |
| 12 | Post-response (same process, background task, no client waiting): settle budget, record breaker outcome + latency stats, write cache, `XADD` trace event, `XADD` shadow sample | Redis | ~1 ms, off-path |

Gateway overhead budget (steps 2–9 + per-chunk forwarding): **p95 < 50 ms**, realistic target **p95 < 15 ms** without semantic lookup, **< 30 ms** with it.

### 4.2 Where the hot path ends

> **The hot path ends when the last byte of the response (the `[DONE]` event for streams) has been flushed to the client.**

Everything after that — budget settlement, cache write, breaker/latency bookkeeping, trace event — runs as a background task in the gateway that only issues a few pipelined Redis commands. Durable work (writing traces to ClickHouse, aggregating dashboards, running evals, shadow comparisons) happens in **other processes** that consume Redis Streams. If Redis is slow at that point, the event is dropped and a `trace_events_dropped_total` metric increments; the user has already been served.

### 4.3 Sequence (streaming, with one fallback)

```mermaid
sequenceDiagram
    autonumber
    participant C as Client (OpenAI SDK)
    participant G as Gateway
    participant R as Redis (state + cache)
    participant E as TEI
    participant P1 as Provider A
    participant P2 as Provider B
    C->>G: POST /v1/chat/completions (stream, Bearer JWT)
    G->>G: verify JWT, load team config, redact PII
    par one round trip
        G->>R: Lua preflight (revoked? RPM, budget reserve)
        G->>R: MGET breaker states
        G->>R: MGET exact entry + meaning candidate
    end
    opt a candidate exists
        G->>E: embed last user message, compare
    end
    Note over G: cache miss - route by policy
    G->>P1: stream request
    P1-->>G: 503
    G->>P1: retry after backoff (jitter)
    P1-->>G: timeout before first byte
    Note over G: A exhausted - fall back (no byte sent yet)
    G->>P2: stream request (translated)
    P2-->>G: chunks
    G-->>C: SSE chunks (OpenAI format)
    G-->>C: data: [DONE]
    Note over G,C: Hot path ends
    G-)R: settle budget, breaker++, latency EWMA, cache SET, XADD trace
```

---

## 5. Component designs

### 5.1 OpenAI compatibility (M1)

**Endpoints (gateway):**

| Method | Path | Purpose |
|---|---|---|
| POST | `/v1/chat/completions` | Main endpoint; non-stream and `stream: true`; `tools`, `tool_choice`, `response_format` (incl. `json_schema`) |
| GET | `/v1/models` | Lists the public model names + aliases the caller's team can use |
| POST | `/v1/feedback` | Online feedback (thumbs up/down) per trace — feeds A/B metrics |
| GET | `/healthz`, `/readyz` | Liveness / readiness (readiness checks Redis reachability) |
| GET | `/metrics` | Prometheus, **internal port only**, never exposed through Caddy |

**Compatibility rules:**

- Request body: accept the full OpenAI chat schema; unknown fields are passed through to OpenAI-format providers and dropped (with a trace note) for others. Unsupported features return a clear `400` (e.g. `n > 1` on a provider that cannot do it).
- Response: always the OpenAI shape — `id`, `object`, `created`, `model` (**the model actually used**), `choices`, `usage`.
- Streaming: `Content-Type: text/event-stream`, each event `data: <json>\n\n`, final `data: [DONE]\n\n`. Heartbeat comment `: ping\n\n` every 15 s while waiting on a slow provider so proxies don't cut idle connections.
- Usage in streams: the gateway always asks providers for usage (OpenAI: `stream_options.include_usage=true`) and only forwards the final usage chunk if the client asked for it.
- Tool calls: streamed as standard `delta.tool_calls[{index, id, type, function: {name, arguments}}]` fragments regardless of provider.
- Errors: OpenAI envelope `{"error": {"message", "type", "param", "code"}}` with a stable `code` catalogue (see §5.17).
- Extra response headers: `X-Tomato-Trace-Id`, `X-Tomato-Provider`, `X-Tomato-Model`, `X-Tomato-Cache: miss|exact|semantic`, `X-Tomato-Fallback: true|false`, `X-Tomato-Prompt-Version` (when used), standard `X-RateLimit-*`.
- Tomato extensions travel in **headers** (so the OpenAI SDK works unchanged via `extra_headers`): `X-Tomato-Route`, `X-Tomato-Prompt` (`name@label` or `name@version`), `X-Tomato-Session-Id`, `X-Tomato-Cache-Control: no-cache`. Prompt variables go in the body field `tomato_variables` (passed with the SDK's `extra_body`).

### 5.2 Provider adapters

One small class per **wire format**, not per provider. This is the one place where an interface pays for itself (Strategy pattern): routing, retries and streaming are written once against it.

```text
ProviderAdapter (abstract)
├── OpenAICompatibleAdapter   → OpenAI, Gemini (OpenAI-compatible endpoint), Groq, Mistral
└── AnthropicAdapter          → Anthropic Messages API (full request/stream translation)
```

Each adapter implements exactly:

- `build_request(chat_request, deployment) -> httpx.Request`
- `parse_response(body) -> ChatCompletion` (non-stream)
- `iter_stream(response) -> AsyncIterator[ChatCompletionChunk]` (stream, already in OpenAI format)
- `extract_usage(...) -> Usage` (prompt, completion, cached tokens)
- `classify_error(status, body, exc) -> ErrorClass` (`RETRYABLE`, `RATE_LIMITED`, `FATAL_CLIENT`, `FATAL_PROVIDER`, `MODEL_UNAVAILABLE`)

**Anthropic translation essentials:** `system` messages → top-level `system`; `tool` role messages → `tool_result` content blocks; OpenAI `tools` → Anthropic `tools` with `input_schema`; stream events `content_block_start(tool_use)` + `input_json_delta` → OpenAI `tool_calls` deltas; `message_start`/`message_delta` usage → OpenAI `usage`; `stop_reason` → `finish_reason` (`end_turn→stop`, `tool_use→tool_calls`, `max_tokens→length`).

For OpenAI-format providers each chunk is decoded once (orjson) so usage can be read, and forwarded unchanged.

**Anthropic specifics (API version `2026-10-21`):** `temperature`, `top_p` and `top_k` are never forwarded (that API version rejects them on every model). Forced `tool_choice` (`required` / a named function) is downgraded to `auto` on deployments flagged `supports_forced_tool_choice=false`. Per-deployment `request_overrides` in the catalog switch thinking off where the model allows it (e.g. `{"thinking": {"type": "disabled"}}`), so OpenAI-format clients never have to round-trip thinking blocks.

One shared `httpx.AsyncClient` per provider per process: keep-alive pool (HTTP/1.1, aiohttp transport), explicit timeouts.

### 5.3 Model catalog and `"model": "auto"`

The catalog (Postgres, projected to Redis, held in memory by the gateway) maps:

- **Deployment** = provider + provider model id + prices + capabilities (`tools`, `streaming`, `json_schema`, `vision`), context window, **quality score** (updated by eval runs), **tier** (`small`, `medium`, `large`).
- **Public names** teams can send: real model ids (`gpt-…`, `claude-…`), plus aliases `tomato-cheap`, `tomato-fast`, `tomato-best`.

Resolution order for the `model` field:

1. Known deployment id → that deployment first, then **same-tier deployments on other providers** as fallbacks (unless the route policy sets `strict_model: true`).
2. Known alias → the policy strategy named by the alias.
3. **Unknown name (including `auto`) → the team's route policy** (§5.4), after the best model of `TOMATO_PREFERRED_PROVIDER` when that is set. Never a 404 — the brief requires this.

Capability filter is applied first: a request with `tools` only considers deployments with `supports_tools`; with `response_format.json_schema` only those that support it (or that we can enforce via repair).

### 5.4 Routing policies (M2)

A **route** is a named use case inside a team (`support-chat`, `refund-agent`, `default`), chosen with the `X-Tomato-Route` header (default `default`). Every team has a `default` route; an unknown route name is a 400 (`param: X-Tomato-Route`) rather than a silent fallback, so a typo cannot hide a misconfiguration. Routes live in Postgres (`route_policies`) and are projected inside the team config, so the gateway reads them from memory. Each route has a policy:

| Field | Meaning |
|---|---|
| `strategy` | `cheapest` \| `fastest` \| `best_quality` \| `weighted` (A/B) |
| `candidates` | ordered allow-list of deployments (empty = all allowed for the team) |
| `strict_model` | disallow cross-model fallback |
| `max_attempts`, `per_attempt_timeout_ms`, `ttft_timeout_ms`, `total_deadline_ms` | resilience knobs |
| `cache` | `{enabled, threshold, ttl_s}` (M4) |
| `guardrails` | `{pii_mode: redact|block, output_schema_repair: true}` (M5) |
| `shadow` | `{deployment, sample_rate}` (G3) |
| `max_output_tokens` | hard cap applied to the request (M3) |

Defaults: `max_attempts = 4`, `per_attempt_timeout_ms = 60 000` (non-stream), `ttft_timeout_ms = 15 000`, `total_deadline_ms = 120 000`. Fields marked with a later milestone are added with it.

**Ranking:**

- `cheapest` — sort by estimated cost of *this* request = `input_tokens × in_price + expected_output × out_price` (integer math, §5.7).
- `fastest` — sort by an exponentially weighted moving average (EWMA, α = 0.2) of time-to-first-token per deployment, kept in Redis (`stats:ttft:{deployment}`, TTL 1 h) and updated after each streamed call (non-stream calls cannot observe the first token). EWMA is O(1) memory and reacts within a few calls. A deployment with no measurement is ranked with a 1 s prior, so it still receives the traffic that measures it.
- `best_quality` — sort by `quality_score` from the latest eval run for that tier (falls back to catalog default).
- `weighted` — deterministic hash of `session_id or trace_id` into weight buckets (sticky A/B assignment).

Ties are broken by the next criterion, then by deployment id (deterministic): cheapest → fastest → id; fastest → cheapest → id; best_quality → cheapest → id. For a known model name the order is: that deployment, then same-tier deployments, then other tiers; `strict_model` keeps only the named deployment. Deployments with an **open** breaker are moved to the end (tried only if everything else fails); half-open ones are allowed only if they win the probe slot.

### 5.5 Resilience: timeouts, retries, fallback, circuit breaker (M2)

#### Timeouts (every network call has one)

- Connect: 2 s. Pool acquire: 1 s.
- **TTFT timeout** (time to first token / first byte): per route, default 15 s — the main signal for a "hung" provider. Non-streaming calls use the per-attempt timeout instead.
- Inter-chunk idle timeout during streams: 30 s (the httpx read timeout, so no timer of our own).
- Total deadline per request: per route, default 120 s, covering every attempt and backoff up to the commit point; an attempt never gets more than what is left of it. Running out returns `504 deadline_exceeded`.
- A timed-out attempt is not retried on the same deployment: it already spent its whole budget, so the next candidate is tried.

#### Error classes and actions

| Class | Examples | Action |
|---|---|---|
| `RETRYABLE` | 500, 502, 503, 504, connect error, read timeout before first byte | retry same deployment once with backoff, then fall back |
| `RATE_LIMITED` | 429 from provider | **no retry on same provider**; mark short cooldown (honour `Retry-After`), fall back immediately |
| `FATAL_CLIENT` | 400 invalid request, 413 context too long | return to caller as 400 — another provider would fail the same way (except context-length: try a larger-context candidate) |
| `FATAL_PROVIDER` | 401, 402 or 403 from provider, or a 400 that says our key is wrong or our credit is used up | fall back, raise alert metric |
| `MODEL_UNAVAILABLE` | 404 from provider (it retired the model) | next model, breaker untouched |

**Backoff:** exponential with full jitter — `sleep = random(0, min(cap, base × 2^attempt))`, `base = 100 ms`, `cap = 2 s`, always bounded by the remaining deadline. Jitter prevents all replicas retrying in lockstep (thundering herd).

**Bounds and final errors:** at most `max_attempts` network calls per request (chaos-failed and skipped providers do not count). A provider that returned 429 or 401/403 is skipped for the rest of the request. When nothing succeeds: every call rejected our credentials → `502 provider_error`; deadline used up → `504 deadline_exceeded`; otherwise `503 all_providers_unavailable` with `Retry-After: 1`. Response headers `X-Tomato-Provider`, `X-Tomato-Model` and `X-Tomato-Attempts` show who answered after how many calls.

#### The streaming commit point

A transparent fallback is only possible **before the first chunk has been sent to the client**. The gateway waits for the provider's first content chunk before flushing anything (headers can go early; data cannot). After the commit point, a mid-stream failure ends the stream with an OpenAI-style error event and `[DONE]`, the trace is marked `stream_interrupted`, and the breaker records the failure. This is a deliberate, documented trade-off.

#### Circuit breaker — state machine

Kept in **Redis** so all gateway replicas share one view of provider health (an in-memory breaker per replica would need N× more failures to trip and would disagree across replicas).

```mermaid
stateDiagram-v2
    [*] --> Closed
    Closed --> Open: failure rate ≥ 50% over last 30 s<br/>with ≥ 10 calls, or 5 consecutive failures
    Open --> HalfOpen: cooldown elapsed (key TTL expires)
    HalfOpen --> Closed: 3 consecutive probe successes
    HalfOpen --> Open: any probe failure<br/>(cooldown doubles, max 5 min)
```

- **Key:** `cb:{provider}` — breakers are per provider, because the outages the brief describes are provider-wide. A per-deployment sub-breaker is added only if measurement shows model-level failures. All of a provider's keys share the `{provider}` hash tag, so each script touches one cluster slot.
- **Counting:** a per-second bucketed window (one hash field per second and outcome) updated by a Lua script (`record_breaker_outcome.lua`) that also drops buckets older than 30 s → O(window) per call, bounded memory, no Python timers. Time comes from Redis `TIME`, so all replicas share one clock.
- **Open → half-open needs no background job:** the "open" marker is a Redis key with TTL = cooldown (base 30 s). A tripped state hash with no open marker is half-open by definition.
- **Half-open probes:** a request may probe only if it wins `SET cb:{provider}:probe <trace_id> NX PX 10000`; others skip the provider. This prevents a stampede onto a barely recovered provider.
- **What counts as a failure:** `RETRYABLE` and `FATAL_PROVIDER` classes. `RATE_LIMITED` uses its own short cooldown key instead (a 429 means "busy", not "broken"). Client errors never count.
- **Chaos failures never touch the breaker** (otherwise the graders' chaos tests would open a real breaker for all tenants).
- **Off the response path:** breaker state, cooldowns and TTFT averages are read once per request in one pipelined round trip; outcomes are written by background tasks the response never waits for. If Redis is unreachable, reads fail open (every provider treated as healthy) and writes are dropped and logged: a Redis blip must not take routing down. This read and the preflight script (§5.7) share one pipelined round trip.

#### Chaos hook

`X-Tomato-Chaos: fail-provider=<name>[,<name>...]` — parsed only when `TOMATO_TEST_HOOKS_ENABLED=true` (names are case-insensitive; a header that names no provider is ignored and logged). Listed providers are treated as failed **without a network call**, for this request only, and skipped like any failed provider; they do not count toward `max_attempts` and never write breaker, cooldown or latency state. They appear as `chaos_failed` in the request's `attempts[]`, recorded in its trace event (§5.12), so fallback is visible. If every candidate is chaos-failed, the gateway returns `503 all_providers_unavailable` — correct behaviour, not a crash.

### 5.6 Authentication — stateless JWT (M1, G1)

#### Team API keys are signed JWTs

- **Signed by the control plane** with an Ed25519 private key (`EdDSA`). The **gateway holds only the public key** (JWKS, rotated by `kid`). A compromised gateway cannot mint keys.
- Format: `tmt_live_<jwt>` — the prefix lets GitHub secret scanning and log scrubbers recognise leaked keys; the gateway strips it before verification.
- Claims: `iss`, `aud=tomato-gateway`, `sub=<key_id>` (also the `jti`), `org`, `team`, `iat`, `nbf`, `exp`, `scope`. **No limits or budgets in the token** — they change, tokens don't.
- Verification is local and stateless: pin `algorithms=["EdDSA"]` (blocks `alg=none` and algorithm-confusion attacks), require `exp`, `aud`, `iss`, allow 30 s clock skew.
- **Revocation** (the one thing pure stateless JWT cannot do): a Redis key `revoked:{team}:{jti}` with TTL = token's remaining lifetime, checked inside the same preflight Lua call (no extra round trip). Revocation is instant and self-cleans when the token would have expired anyway.
- The control plane stores only key metadata (id, name, last 4 chars, created_by, expires_at, revoked_at) — **never the token**. It is shown once at creation.

#### Admin users (UI, control plane API)

- Password hashing: Argon2id. Optional OIDC SSO later.
- **Access token:** stateless JWT (EdDSA), 15-minute lifetime, held in memory by the UI, sent as `Authorization: Bearer`.
- **Refresh token:** opaque random value in an `HttpOnly; Secure; SameSite=Strict` cookie scoped to `/api/auth/refresh`, rotated on every use, stored hashed in Postgres with reuse detection (reuse of an old refresh token revokes the whole family). This is the standard, honest form of "stateless JWT": stateless for every API call, stateful only for the rare refresh.
- **Authorization:** role claims `platform_admin`, `org_admin`, `team_admin`, `team_viewer`; every control-plane query is filtered by the caller's org/team on the server (never trust the UI).
- **As built:** team keys as above, with the public keys read from settings (the JWKS endpoint is not built: OPEN_QUESTIONS item 3). Admin users, refresh cookies and roles are **cut for time**: the control plane's admin API takes one admin token (`TOMATO_ADMIN_TOKEN`, compared in constant time; the API is not mounted without it), every audit row records the actor `admin`, and the Admin UI keeps the token in an httpOnly cookie (§5.19). FINAL_DAY_PLAN §3 D2.

### 5.7 Budgets, rate limits, usage accounting (M3)

#### Money

- All money is **integer micro-rupees** (`1 ₹ = 1,000,000 µ₹`) in Python, Redis, Postgres (`BIGINT`) and ClickHouse (`Int64`). No floats anywhere in money paths. Input token prices are tiny (a fraction of a paisa per 100 tokens), so paise are too coarse.
- Provider prices are stored in USD per million tokens (`NUMERIC`) with an FX rate table; the control plane precomputes `µ₹ per million tokens` (input, output, cached input, cache write) per deployment whenever a price or FX rate changes and projects it to Redis.
- Cost of a call = `ceil((uncached_input × in_price + cached_tokens × cached_price + cache_write_tokens × cache_write_price + completion_tokens × out_price) / 1_000_000)`, integer arithmetic, rounded up once. Anthropic bills prompt-cache writes at 1.25× its input price, so cache writes have their own catalog price (the input price when a deployment has none); without it a prompt-cached call would be under-counted.

#### Per-key requests per minute — GCRA

Generic Cell Rate Algorithm in a Lua script: one key per API key storing a single timestamp ("theoretical arrival time"). O(1) memory and time, exact, burst = `rpm` (so `rpm: 2` allows two requests immediately, the third inside the minute gets 429). A sliding-window log would need O(rpm) memory per key; a fixed window allows 2× bursts at window edges. Time comes from Redis `TIME`, so all replicas share one clock, and the key expires when its timestamp passes.

One preflight script runs revocation, RPM and the budget reservation, in that order (401 `api_key_revoked`, then 429 `rate_limit_exceeded`, then 429 `budget_exceeded`), in the same pipelined round trip as the breaker read. **A refused request writes nothing:** it uses no RPM slot and reserves no money, so `X-RateLimit-Remaining-Requests` stays honest and a team that ran out of money is not also rate-limited when money is added. A key without an RPM limit is unlimited (a team default arrives with the admin API). Every response for a limited key carries `X-RateLimit-Limit-Requests`, `X-RateLimit-Remaining-Requests` and `X-RateLimit-Reset-Requests`.

#### Per-team ₹ and token budgets — reserve, then settle

Concurrent requests must not overspend, so the check is atomic and **reserves** before calling the provider:

1. **Preflight (Lua, atomic):** `available = limit − spent − Σ(in-flight reservations)`. If `available ≤ 0` → 429 `budget_exceeded`. Otherwise reserve `min(estimate, available)` where `estimate = input_tokens (length-based estimate, ~4 characters per token) × in_price + max_output_tokens × out_price` of the most expensive candidate.
2. Reservations live in a hash `budget:{team}:{period}:resv` with **one field per request and a per-field TTL (`HEXPIRE`, Redis ≥ 7.4)** — if a gateway replica crashes mid-request, its reservation evaporates by itself. No Python sweeper.
3. **Settle (Lua, after response):** delete the reservation field, add the **actual** cost/tokens from the provider's `usage` to `spent`.

Two modes per team:

- **Soft** (default): reserve `min(estimate, available)`, refuse only when `available ≤ 0`. Total spend ≤ limit + Σ over in-flight requests of (actual cost − reserved amount). Each term is at most that request's own estimate and is positive only for requests that took the last slice of the budget.
- **Strict** (`budgets.strict`): reserve the full estimate or refuse. It overshoots only if the prompt-token estimate was low.

Because a reservation holds money until it is settled, concurrent requests against a nearly spent budget can be refused while others are still in flight; one at a time, the rest of the budget is used. The estimate uses the most expensive eligible candidate and the request's output cap (`max_tokens`, else the route's `max_output_tokens`, else the deployment maximum), so a fallback can never cost more than was reserved. The token budget is reserved and enforced the same way, on its own.

The period is the calendar month in **India Standard Time** (fixed UTC+05:30, no daylight saving), computed by the gateway. Settlement runs in the background after the last byte, for every request, with or without a budget, so adding a budget mid-month is accurate at once. A request that used no tokens (all attempts failed before output, a 4xx from the provider, the client left before the first chunk) releases its reservation at no charge.

Budget period keys (`budget:{team}:2026-12`) carry a TTL of the period + 35 days. Durable record of spend is the trace store; a daily reconciliation job compares Redis `spent` with ClickHouse `sum(cost)` and alerts on drift. If Redis-state is lost, the counter is rebuilt from ClickHouse.

#### Usage accounting matches the provider

- Tokens are **always taken from the provider's `usage`**, never re-counted, for every attempt (failed attempts that consumed tokens are billed too and visible in the trace).
- Streaming: usage comes from the final chunk (OpenAI) or `message_start` + `message_delta` (Anthropic).
- Client disconnects mid-stream: the upstream request is cancelled (stops cost); tokens generated so far are estimated from the streamed text length and the trace is flagged `usage_estimated=true`.
- Cache hits cost ₹0 for the team; the trace records `saved_micro_inr`.
- The repair retry (§5.9) is billed and traced as a second attempt of the same request.

#### Clear 429s

```json
HTTP/1.1 429 Too Many Requests
Retry-After: 21
X-RateLimit-Limit-Requests: 60
X-RateLimit-Remaining-Requests: 0
X-RateLimit-Reset-Requests: 21s

{"error": {"message": "Rate limit of 60 requests/min exceeded for this API key. Retry after 21s.",
           "type": "rate_limit_error", "param": null, "code": "rate_limit_exceeded"}}
```

Budget exhaustion uses the same status with `type: "insufficient_quota"`, `code: "budget_exceeded"`, a message naming the limit, the period and when it resets, and `Retry-After` set to the seconds until then:

```text
Monthly budget of ₹5.00 for this team is used up (December 2026). It resets on 1 January 2027 at 00:00 IST.
```

Amounts are shown exactly, with at least two decimals (`₹0.002`), never rounded to paise. `budget_inr: 0` refuses every request at once.

### 5.8 Semantic cache (M4)

#### Two layers

1. **Exact cache** (Redis-cache, `GET`): key `cache:x:{team}:<sha256>` over the canonical request: route, the route's routing fields (strategy, candidates, strict_model), requested model, the whole conversation **after PII redaction** and every field sent to the provider, serialized with sorted keys. No fingerprint of the raw personal values goes into the key: the provider only sees placeholders, so two requests that differ only in a phone number get the same answer and may share it, and phone numbers stay out of Redis key names (M5 D7, revising M4 D19). `stream` is left out, so streamed and non-streamed calls share an entry. O(1). Catches retries and identical calls.
2. **Semantic cache**: key `cache:m:{team}:<sha256>` over the same canonical request, with the last user message replaced by its *telling words* (`question_words.py`). The entry holds the answer and the vector of the question it answered. Both keys are read in one `MGET`; on an exact miss with a candidate, the new question is embedded and compared. No vector index: the key leaves at most one candidate (ADR-0006).

#### Eligibility — what is never cached

Checked before any cache I/O; such a request is neither read nor written, and is reported as `X-Tomato-Cache: bypass`.

- Requests with `tools` / `tool_choice` or tool-role messages (agent steps depend on live data).
- Images or any other non-text part (only text is keyed and embedded, so two different pictures would look alike).
- Output-shaping fields (`response_format`, `logprobs`, …): a stored answer cannot be schema-checked again or carry logprobs.
- An explicit `temperature > 0.3` unless the route opts in (the caller asked for variety). An unset temperature is eligible.
- `X-Tomato-Cache-Control: no-cache`, the chaos header (chaos tests must exercise routing), or a route with the cache disabled.
- Responses are kept only when complete: one choice, `finish_reason` `stop`, no tool calls, non-empty text, provider-reported usage (so the stream was not cut short), below the entry size cap. Errors, refusals, schema-invalid outputs and interrupted streams are never stored.

#### Order on the hot path, and money

The exact `GET` runs alongside the admission pipeline (step 7), so a miss adds no round trip. Admission decides first: a request refused for its key, rate limit or budget is refused even when its answer is cached, so a cache hit still counts against RPM and a team out of budget gets nothing. A hit settles at ₹0 (its reservation is freed), returns the original `usage`, a fresh `id` and `created`, `X-Tomato-Attempts: 0` and no provider header, and its trace records `saved_micro_inr`. The write happens after the response, in the background, with the route's TTL.

#### How we stop the cache from serving a wrong answer

This is the walkthrough question; the answer is layered:

1. **Hard isolation by team:** every key starts with the team's id. There is no search across entries, so a cross-team hit is impossible by construction, and a test proves it.
2. **Same context:** the key covers the system prompt, rendered prompt version, earlier turns, route, routing settings, model and sampling settings. Promoting a prompt version therefore invalidates the cache naturally.
3. **Same telling words, in the same order.** Only listed filler ("the", "please", "how do I" / "how can I") may differ. Numbers, IDs, placeholders, negations, names and unknown words must be the same. This is what stops "refund order 4521" / "4512", "before" / "after" and "Delhi to Mumbai" / "Mumbai to Delhi", which the model scores up to 0.9996.
4. **Similarity threshold:** the full wordings must also be at least 0.92 alike (per route, 0.80 to 1), which judges the filler that was left out.
5. **TTL:** per route, default 1 h; Redis expiry, no cleanup job.
6. **Only good answers enter the cache** (eligibility rules above).
7. **Escape hatch:** `X-Tomato-Cache-Control: no-cache` and a per-route kill switch from the admin UI.

#### Hit-rate metric

Prometheus counter `cache_requests_total{team,layer,result}` (`result` = `hit`, `miss`, `bypass`, `error`) on the gateway's internal port, plus `cache_writes_total{layer,result}` and `cache_embedding_seconds`; the `semantic` layer is counted only after an exact miss; the trace stores `cache` (`miss|exact|semantic|bypass`), `cache_similarity` for a semantic hit and `saved_micro_inr`; the ClickHouse rollup adds `exact_hits`, `semantic_hits` and `saved_micro_inr` per minute, so the dashboard shows the hit rate per team and route, and ₹ saved. `bypass` keeps "missed" apart from "not allowed to use the cache".

#### Streams from cache

Cached responses are stored as the final completion. For `stream: true` callers they are replayed as properly formed SSE chunks (split into word groups) so clients cannot tell the difference except via `X-Tomato-Cache`.

#### Embedding

Self-hosted **Text Embeddings Inference (TEI)** with `intfloat/multilingual-e5-small` (384 dimensions, handles Hindi and English; about 25 ms per question on the development laptop's CPU). It runs in its **own container**, so embedding never steals gateway CPU. A lookup waits at most 200 ms (`TOMATO_TEI_TIMEOUT_S`), and only when a likely answer exists; an answer's own vector is made in the background after the response. On timeout or error the request is a miss, logged and counted.

### 5.9 Guardrails (M5)

Built in two parts (`M5_PLAN.md`): **M5a** (PII, keyword topics, JSON output) is built; **M5b** (topics by meaning) is built with the semantic cache, as it needs the same embedding.

Order on the hot path: parse and route → **input guardrails in memory** (redact or refuse PII, then the topic check) → cache key over the redacted request → admission → provider → **output check** before anything is sent. An input refusal happens before admission, so it uses no rate-limit slot and reserves nothing, but it is still traced.

#### PII redaction — before the provider and before any log

`tomato_common.pii.PiiRedactor`, run on every forwarded free-text field: message content of every role (strings and text parts), tool-call `arguments` of earlier assistant turns (kept valid JSON), the `user` field and string values in `metadata`. Tool definitions and images are not touched.

| Type | Rule | False-positive control |
|---|---|---|
| Phone (India) | optional `+91`/`91`/`0` prefix, then `[6-9]\d{9}`, single spaces/hyphens allowed between groups | must not touch a letter, digit or hyphen on either side (`ORD-9876543210` and longer digit runs are left alone) |
| Email | RFC-5322-lite pattern | — |
| Aadhaar | 12 digits, first digit 2–9, optional space/hyphen every 4 digits | **Verhoeff checksum** must pass; a failing 12-digit run is left alone |
| PAN | `[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]` (4th char = holder type) | case-insensitive, whole word |

- **One compiled regex with named alternation groups → a single O(n) pass**, not one pass per pattern.
- Placeholders are typed and numbered by first appearance across the request: `[PHONE_1]`, `[EMAIL_1]`, `[AADHAAR_1]`, `[PAN_1]`. The same value (after normalising: digits for phone/Aadhaar, case for email/PAN) gets the same placeholder, and the same conversation gets the same numbering on every turn.
- **Placeholders are never turned back into values** (ADR-0007). "Repeat my phone number" returns `[PHONE_1]`.
- Route setting `guardrails.pii_mode`: `redact` (default) or `block` (`400 pii_detected`, naming the types, never the values).
- **Defence in depth for logs:** every service's structlog chain runs a `redact_pii` processor over every string value, nested values and exception text included. Traces hold `pii_counts` (type → count), never values.
- **Hindi (partial bonus):** Devanagari digits (`०–९`) are mapped one-to-one to ASCII for matching, so positions stay exact and the original text is what gets replaced.

Known limitation (documented and tested): a bare 10-digit number starting with 6–9 looks like a phone number. Mock order IDs use a prefix (`ORD-…`), which is never matched.

#### Blocked topics

Per-team list, projected into the team config (`blocked_topics`) by every command that publishes a team, and replaced with `tomato-control set-blocked-topics`.

1. **Keyword / phrase match (M5a):** NFKC + case-fold + Devanagari digits, every non-letter/digit becomes a space; an Aho–Corasick automaton holds each topic as a padded whole word or phrase, plus simple `s`/`es` plurals → O(text length), independent of the number of topics. The automaton is built once per topic list (bounded LRU). Only **user** messages are checked: a team's own system prompt often names what it forbids.
2. **Embedding similarity (M5b):** measured with the real model and left out, because it refused normal questions (`M5_PLAN.md`, section M5b).
3. Blocked → `400 blocked_topic` naming the topic (the team's own setting). The check runs before the cache, so a cached answer is never served for a newly blocked topic. Traced as `blocked_topic`.

#### JSON-schema output validation with one repair retry

Triggered by `response_format` `json_schema` (valid JSON matching the schema) or `json_object` (valid JSON, top level an object).

1. The schema is checked on arrival. A broken schema or a remote `$ref` is `400 invalid_request` (`param: response_format`) before any provider call; remote references are never fetched (SSRF).
2. Draft 2020-12 validators are compiled once per canonical schema (bounded LRU).
3. The final text answer is checked (a tool call is passed through). One surrounding code fence is removed and the clean JSON is returned.
4. If invalid: **exactly one repair call**: original messages + the invalid answer + up to 10 validation errors, temperature 0. The same deployment answers first, then the route's other candidates, through the normal attempt runner (retries, fallback, breaker, chaos) and within the request's remaining deadline.
5. Valid → `X-Tomato-Schema: valid` or `repaired`. Still invalid, or the repair could not be made → `422 schema_validation_failed` with up to 5 errors. Route setting `guardrails.schema_repair: false` makes an invalid answer a 422 at once.
6. Both calls are billed: one meter per provider call, the sum is charged, and the returned `usage` is the sum. A strict budget reserves for two calls.
7. Streaming + schema: the provider is called without streaming, the answer is checked (and repaired), then replayed as SSE. The client receives nothing until it is valid; that lost incremental output is the stated trade-off.
8. Anthropic serves JSON requests through a system instruction ("Reply with only a JSON value that matches this JSON schema: …"); validation and repair guarantee the result.

### 5.10 Prompt registry (M6)

- **Prompt** (`name`, team, description) → **versions** (immutable: `template`, `variables` JSON schema, default model/params, optional output schema, `created_by`, `created_at`, `content_hash`) → **labels** (`production`, `staging`, custom) pointing to a version.
- Templates use a **minimal `{{variable}}` substitution** — not Jinja (no code execution, no server-side template injection). Missing or extra variables → `400 prompt_variables_invalid`, validated against the version's variable schema.
- Calling: header `X-Tomato-Prompt: refund-agent@production` + body `tomato_variables`. The gateway renders the template into the system/user messages.
- **Promote without deploy:** moving a label is one row update in Postgres + an outbox event → Redis config projection → pub/sub invalidation → every gateway replica uses the new version on its next request (target < 1 s). Rollback = move the label back. Every move is in the audit log.
- Each trace records `prompt_name`, `prompt_version`, `prompt_label`, so "which version is live and what did it do" is always answerable.
- **As built (M6a):** a version holds chat `messages` (system/developer/user/assistant) whose text may contain `{{name}}`, a variables schema and an optional `temperature`. On save the schema must declare exactly the placeholders used; it is then closed (`additionalProperties: false`, all placeholders `required`), so missing, extra and wrong-type variables are one schema check. Versions are immutable in the database (a `BEFORE UPDATE` trigger); numbers come from a row lock on the prompt. All versions and labels are projected in `TeamConfig.prompts`; the gateway renders before the guardrails and the cache key (variables are redacted too, and a promote changes the key by itself) and puts the rendered messages before the caller's own. `name@v3` pins a version, `name@label` picks a label, a bare name means `production`. Admin writes go through `/api/v1` with one admin token (`TOMATO_ADMIN_TOKEN`; the API is not mounted without it) and write their `audit_log` row in the same transaction. The outbox step is cut for time: the service publishes right after commit, as the other config changes do. A session id (`X-Tomato-Session-Id`) is traced to group one conversation's calls.

### 5.11 Evals (M6)

- **Dataset** = named list of items: `variables` (inputs), `expected` (reference output or JSON), optional `tags`. Import from JSONL/CSV, batch insert.
- **Eval run** = dataset × **variants** (prompt version × deployment), e.g. `{v1, v2} × {model A, model B}` = 4 variants.
- **Execution:** the control plane writes the run and enqueues one job per (item, variant) to the `stream:eval` Redis stream. Eval workers consume with bounded concurrency, call **the gateway** (as the internal `platform-evals` team, with `X-Tomato-Cache-Control: no-cache`), so every eval call is traced, costed and goes through the same code users hit.
- **Idempotent and resumable:** results table has a unique key `(run_id, item_id, variant_id)`; a crashed worker's pending messages are reclaimed with `XAUTOCLAIM`; reprocessing is an upsert.
- **Scorers** (per dataset): `exact_match`, `json_fields_match`, `regex`, `numeric_tolerance`, `embedding_similarity`, `llm_judge` (rubric; judge model must differ from the candidate models to reduce self-preference bias).
- **Report:** per variant — accuracy (mean score, with 95% bootstrap confidence interval), p50/p95 latency, total and per-item ₹ cost, error rate, schema-valid rate; head-to-head table v1 vs v2 per model; per-item diff view. Aggregation is done in **one SQL query per run** (`GROUP BY variant_id`), not in Python loops.
- **Feedback loop:** a finished run can (a) promote the winning prompt version (one click → label move) and (b) update deployment `quality_score` used by `best_quality` routing.
- **As built (M6b):** the worker (`tomato-control eval-worker`) calls the gateway as **the team that owns the run**, with a short-lived key it signs for that run (key id `eval-<run id>`, never stored), not as a separate `platform-evals` team: the gateway only resolves a team's own prompts. Eval calls therefore count against that team's budget. Each call pins the variant's deployment by id; an answer from another model is stored as an error. Results are written with `ON CONFLICT DO NOTHING` after the run row is locked, so the run is marked `done` exactly once, by whichever worker stores the last result. Scorers built: `exact_match`, `json_fields_match`, `regex`, `numeric_tolerance`; the 95% interval is the Wilson score interval (scores are 0/1). `llm_judge` and `embedding_similarity` wait for real models and TEI; updating `quality_score` is cut for time.

### 5.12 Trace pipeline (M7)

```text
gateway ──XADD (MAXLEN ~ 1M)──► Redis stream "stream:traces"
                                     │ consumer group "trace-writers"
                                     ▼
                     trace worker × N: XREADGROUP COUNT 1000 BLOCK 1000
                                     │ batch insert (one INSERT per batch)
                                     ▼
                              ClickHouse traces
                                     │ materialized views
                                     ▼
                      per-minute rollups (team, route, deployment)
```

- **Non-blocking:** the gateway's `XADD` runs after the response, with a 2 s timeout; on failure the event is dropped and logged. The stream is capped (`MAXLEN ~`) so a dead worker cannot exhaust Redis memory; queue lag is a metric with an alert.
- **One event per request:** served, refused (401 revoked key, 429, 4xx), failed, or interrupted mid-stream. The request's ledger builds it in the endpoint, from what the request already knows (route, strategy, `attempts[]`, usage, cost), and closes exactly once, which also settles the budget. A request with an invalid key has no team, so it is logged but not traced. Every response, errors included, carries `X-Tomato-Trace-Id`.
- **At-least-once + idempotent:** the worker acknowledges (`XACK`) only after ClickHouse confirms the insert. Both tables keep a deduplication window, so a retried batch (the same rows again) is dropped by the server. An event that comes back in a *different* batch (a worker died between insert and acknowledge) is merged away by `ReplacingMergeTree` (exact reads use `FINAL`) but is counted twice in the per-minute rollup; that needs a crash at one exact moment and is accepted.
- **Failures:** ClickHouse unreachable → the worker retries the same batch with backoff; the messages stay pending and no redelivery is counted, so an outage delays traces but never dead-letters them. Any other failure leaves the batch pending; a message idle for 60 s is reclaimed (`XAUTOCLAIM`) by any worker. A message delivered 5 times without success, or one that cannot be decoded, moves to `stream:traces:dlq` with the reason.
- **Batching:** ClickHouse wants few large inserts; the worker flushes at 1000 events or 1 s, whichever comes first (`BLOCK` read, no sleep-polling).

**Trace record** (one row per request): `trace_id`, `ts`, `org`, `team`, `key_id`, `route`, `session_id`, `prompt_name/version/label`, `requested_model`, `served_provider`, `served_model`, `strategy`, `attempts` (array of `{provider, model, status, error_class, latency_ms, chaos}`), `fallback_used`, `cache` (`miss|exact|semantic|bypass`), `cache_similarity`, `prompt_tokens`, `completion_tokens`, `cached_tokens`, `cost_micro_inr`, `saved_micro_inr`, `latency_ms`, `ttft_ms`, `gateway_overhead_ms`, `status_code`, `error_code`, `pii_counts` (by type — counts, never values), `blocked_topic`, `schema_result` (`valid|repaired|failed`, empty when no JSON was asked for), `stream`, `usage_estimated`, `ab_variant`, and — only if the team enables content capture — redacted `request_messages` and `response_text`. Retention via ClickHouse `TTL` (metadata 400 days, content 30 days). The event schema lives in `tomato_common.traces`; fields owned by later phases (cache, guardrails, prompt, session, A/B, gateway overhead, content) are added with defaults when those phases land, so older events stay readable.

### 5.13 Dashboard and metrics (M7)

Two audiences, two tools — no overlap:

| Audience | Tool | Data | Shows |
|---|---|---|---|
| Product / finance / team leads | Admin UI dashboard | ClickHouse rollups via control plane | p50/p95 latency, error rate, spend by team (₹), tokens, cache hit rate, fallback rate, top routes/models, budget burn-down |
| Platform on-call | Grafana | Prometheus scraping each service | gateway overhead histogram, provider latency/error per provider, breaker state, Redis latency, stream lag, DLQ size, TEI latency |

Dashboard queries hit **AggregatingMergeTree rollups** (`quantilesState`, `sumState`, `countState` per minute × team × route × deployment), so a 30-day view reads thousands of rows, not millions.

- **As built (M7):** the admin UI's figures come from `GET /api/v1/dashboard` (rollup only: per team, all teams via `GROUPING SETS`, and per hour), and traces from `GET /api/v1/traces`, `/traces/{id}` and `/sessions/{id}` (`traces FINAL`, numbered pages inside a time window, skip indexes from `004`). The control plane's ClickHouse client is optional and made on first use, so ClickHouse being down only turns these views into 503. Grafana dashboards and alert rules are cut for time; the Prometheus metrics exist.

### 5.14 Config propagation: control plane → gateway

The gateway must never query Postgres, yet a team created by the test hook must work on the very next request.

1. Control plane writes the change in a Postgres transaction **together with an `outbox` row** (transactional outbox).
2. After commit, the control plane **immediately** writes the projection to Redis (`cfg:team:{id}`, `cfg:catalog`, `cfg:prompt:{name}` — versioned JSON) and publishes the **full new config** on the `cfg:updates` channel. This is the synchronous fast path.
3. The outbox relay retries any projection whose fast path failed (Redis blip), then marks the outbox row done. This guarantees eventual delivery without two-phase commit.
4. Gateways keep an in-process config map (small, read-mostly, size-bounded). A `cfg:updates` message carries the complete new config with a version, so a gateway replaces its cached copy directly (newer version wins) — no invalidate-then-reread race. On a miss they `GET` from Redis once. On startup, and after every pub/sub reconnect, they reload the catalog and clear the team cache, because messages may have been missed while disconnected.

Until the outbox relay exists (Phase 6), `tomato-control project-all` re-publishes every team and the catalog; it is the repair path if a post-commit Redis write ever fails.

Result: config is read from memory on the hot path, changes are visible in under a second, and nothing is lost if Redis hiccups.

- **As built:** steps 2 and 4. The outbox relay (step 3) is **cut for time**: the control plane writes the projection and publishes right after commit, and `tomato-control project-all` is the repair path. Gateways replace their copy from the pub/sub message; with real Redis this is under a second. The local stand-in Redis cannot deliver pub/sub between processes, so the live checks here only show a change reaching a gateway that has not cached the team yet (OPEN_QUESTIONS item 9).

### 5.15 Shadow traffic (G3)

- Route policy `shadow: {deployment, sample_rate}`. After the primary response completes, the gateway (with probability `sample_rate`) `XADD`s the **already-redacted** request plus the primary's output, latency and cost to `stream:shadow`.
- The shadow worker calls the gateway with the candidate deployment (internal `platform-shadow` team so cost is attributed to the platform, not the product team), and records: latency, cost, output similarity (embedding cosine), schema-valid rate, optional LLM-judge preference.
- **Comparison report** in the admin UI per (route, candidate): win/tie/loss, Δ latency p50/p95, Δ cost, agreement rate, sample pairs.
- The user's request is never delayed or changed by shadowing.
- **As built (G3):** only complete plain text answers from a provider are copied (no cache hits, JSON-format requests or tool calls); the copy is redacted and at most 64 KB; the stream is `stream:shadow` (`MAXLEN ~100000`). Similarity is word-level for now: normalised exact match and Jaccard overlap. The report compares latency and cost over the pairs the candidate answered; win/tie/loss and embedding similarity wait for a judge model and TEI.

### 5.16 A/B routing with online metrics (bonus)

- Route policy `strategy: weighted` with variants (deployment and/or prompt label) and weights.
- Assignment: `hash(session_id or key_id) mod 10000` → sticky per user/session; recorded as `ab_variant` on the trace.
- Online metrics per variant (ClickHouse): latency p50/p95, cost, error rate, schema-valid rate, cache hit rate, **feedback score** (`POST /v1/feedback {trace_id, score}`), and for the refund agent, resolution rate. UI shows them side by side with sample sizes and confidence intervals.

### 5.17 Error code catalogue (gateway)

| HTTP | `code` | When |
|---|---|---|
| 400 | `invalid_request` | schema/field errors; unknown `X-Tomato-Route` (`param` names the header) |
| 400 | `blocked_topic` | blocked-topics policy |
| 400 | `pii_detected` | PII in `block` mode |
| 400 | `prompt_variables_invalid` | registry prompt variables wrong |
| 401 | `invalid_api_key` | missing / malformed / bad signature / expired |
| 401 | `api_key_revoked` | revoked key |
| 403 | `model_not_allowed` | model outside team's allow-list |
| 413 | `request_too_large` | body over limit |
| 422 | `schema_validation_failed` | output invalid after one repair |
| 429 | `rate_limit_exceeded` | per-key RPM |
| 429 | `budget_exceeded` | team ₹ or token budget |
| 502 | `provider_error` | upstream failed with a non-retryable provider error |
| 503 | `all_providers_unavailable` | every candidate failed / breaker-open / chaos-failed (`Retry-After: 1`) |
| 503 | `state_store_unavailable` | Redis unreachable for over 60 s and the team has a budget (`Retry-After: 1`) |
| 499 | `client_closed_request` | the client left before the response ended; never sent, recorded in the trace |
| 504 | `deadline_exceeded` | total deadline hit |

Messages are written for humans and never contain stack traces, provider keys or internal hostnames.

### 5.18 Reference agent (M8)

**Refund-resolution agent** (`apps/refund-agent`), a separate service:

- **Mock orders DB** (own Postgres database `orders`): customers, orders, order items, deliveries (timestamps, status), payments, refunds. Seeded with realistic Indian food-delivery data (₹ amounts, cities, restaurants) and deliberately tricky cases: late delivery, missing item, already refunded, refund window expired, high-value order, partial refund.
- **Tools** (OpenAI tool format):
  - `get_customer_orders(customer_id, limit)`
  - `get_order(order_id)`
  - `check_refund_eligibility(order_id, reason)` — **business rules live here in code**, not in the prompt (window ≤ 48 h after delivery, not already refunded, reason category valid, amount caps)
  - `issue_refund(order_id, amount_inr, reason, idempotency_key)` — re-checks eligibility server-side, enforces caps (above ₹1,000 → requires escalation), idempotent
  - `escalate_to_human(order_id, summary)`
- **Authorization:** the agent session is bound to one `customer_id`; tools refuse orders of other customers even if the model asks (prompt-injection safe by design).
- **Loop:** OpenAI SDK with `base_url = <gateway>/v1`, the team key, `X-Tomato-Route: refund-agent`, `X-Tomato-Prompt: refund-agent@production`, `X-Tomato-Session-Id: <session>`; max 8 tool steps; temperature 0.
- **UI:** a small chat page (pick a demo customer, chat) with a "View trace" link per turn → admin UI session view showing every LLM call, tool calls, provider, tokens, ₹ and latency in order.
- **Eval dataset** for M6: ~30 refund scenarios with expected decisions (`approve`, `deny`, `escalate`, amount) — used to compare `refund-agent` prompt v1 vs v2 on two models.

- **As built (M8):** `apps/refund_agent` (package `tomato_refund_agent`). The orders database has customers, orders, order items, refunds, escalations and the chat history; deliveries and payments are columns of `orders` (status, promised and delivered times, total). The customer id is never a tool argument: it comes from the session, so `get_customer_orders` takes only `limit`. History is stored per turn (`agent_messages`, keyed by session, turn and position), so the service keeps no state and two turns of one session at once give 409. The chat page and the "View trace" link come with G1 and M7; every turn already returns its gateway trace ids.

### 5.19 Admin UI (G1)

Next.js app, talking only to the control plane API. Screens: Login · Overview dashboard · Teams (budgets, members) · API keys (create — shown once, revoke, rotate) · Routing policies (form + JSON view, validation) · Model catalog & prices · Prompts (versions, diff, labels, promote/rollback) · Datasets · Eval runs (create, live progress, comparison report, promote winner) · Traces (filter by team/route/status/provider, detail with attempts) · Agent sessions · Shadow reports · A/B experiments · Audit log.

- **As built (G1):** `apps/admin-ui`. Screens: login, dashboard, traces (list, detail, session), prompts (versions side by side, labels, promote/rollback), evals (datasets, run form, report with charts, promote winner), teams (searched and paged) with their keys, budgets, limits, topics and routes as forms, AI providers, agent chat, audit log. One admin token instead of users and roles (FINAL_DAY_PLAN §3 D2); the login page takes one username and password (set on the UI's server), which unlock that token, kept in an httpOnly cookie; pages fetch on the server and browser writes go through the UI's own `/bff/*` routes, so the token never reaches page JavaScript. The *Shadow traffic* screen (G3) shows each route's shadow comparison. The *AI providers* screen shows each provider's key state (set or not, never the key), breaker state and prices; the control plane gets the state from the gateway's internal `GET /internal/providers`, because only the gateway holds provider keys. Every list that grows has numbered pages with a total. A numbered page needs `OFFSET`, whose cost grows with the page number, so the team and audit queries skip rows in the index alone and read only the page itself from the table. Team pickers search on the server instead of loading all teams. Model catalog editing, a prompt diff view and A/B experiments are not built.

### 5.20 MCP server (bonus)

`services/mcp_server` (package `tomato_mcp`, official Python SDK) lets an AI app ask about the platform: "which team spent the most yesterday?". It calls no model itself.

- **Tools, all read-only:** `spend_by_team`, `spend_by_day`, `team_report` (with the share of this month's budget), `problem_requests` (failed or slowest), `request_details`, `provider_health`, `list_teams`. There is no free-form SQL tool.
- **Transport:** Streamable HTTP at `/mcp`, stateless with JSON answers, so any replica can serve any call.
- **Sources:** figures come from ClickHouse (`traces_minute`, the dashboard's rollup; `traces FINAL` for single requests) with `readonly` and a 10 s limit on every query, at most four at a time. Names, budgets, provider state and request details come from the control plane's admin API through a client that has only a GET method. It has no Postgres access.
- **Access:** its own bearer token (`TOMATO_MCP_TOKEN`, at least 32 characters, constant-time comparison), checked before any MCP message is read, plus the SDK's host-name check. It holds the admin token on the internal network; the token never appears in an answer or a log.
- **Days are Indian days**, as for budgets. An empty period says so and names the last day with requests.
- **Runs in its own container** behind the Compose profile `mcp`. Nothing depends on it; when it is down only `/mcp` fails.

Plan and decisions: `MCP_PLAN.md`. Not built: OAuth sign-in, users and roles, prompt and eval tools.

---

## 6. Data model

### 6.1 Postgres (control plane — source of truth)

Normalised (3NF), every relation has foreign keys, `NOT NULL` where required, `CHECK` constraints for enums and non-negative money, and indexes only for real query patterns (such as `teams (name, id)` for the paged team list).

| Table | Key columns | Notes |
|---|---|---|
| `organizations` | id, name, slug | tenant root |
| `users` | id, email (unique, citext), password_hash, status | |
| `memberships` | user_id, org_id, team_id (nullable), role | unique (user, org, team) |
| `teams` | id, org_id, name, slug, status | unique (org_id, slug) |
| `api_keys` | id (= JWT jti), team_id, name, last4, scopes, rpm_limit, expires_at, revoked_at, created_by | **never the token**; `rpm_limit` null = unlimited |
| `budgets` | team_id, limit_micro_inr, limit_tokens, strict | one per team, monthly (IST); at least one limit; alert thresholds arrive with the dashboard |
| `rate_limits` | team_id, rpm | team default RPM (admin API); per-key limits live on `api_keys` |
| `providers` | id, name (`openai`, `anthropic`, `gemini`), adapter, base_url, enabled | name = chaos name |
| `deployments` | id, provider_id, model_id, tier, caps (flags), context_window, max_output_tokens, price_in/out/cached/cache_write (USD per 1M, NUMERIC), quality_score | cache-write price null = input price |
| `model_aliases` | alias, strategy | `tomato-cheap` → `cheapest` |
| `fx_rates` | currency_pair, rate, effective_at | |
| `routes` | id, team_id, name, strategy, strict_model, timeouts, cache cfg, guardrail cfg, max_output_tokens | unique (team, name) |
| `route_candidates` | route_id, deployment_id, position, weight | ordered allow-list / A/B weights |
| `blocked_topics` | id, team_id, topic, status | |
| `blocked_topic_exemplars` | topic_id, text | vectors live in Redis |
| `prompts` | id, team_id, name, description | unique (team, name) |
| `prompt_versions` | id, prompt_id, version (int), template, variables_schema, output_schema, params, content_hash | unique (prompt_id, version); immutable |
| `prompt_labels` | prompt_id, label, version_id, updated_by, updated_at | unique (prompt_id, label) |
| `datasets`, `dataset_items` | … | items batch-inserted |
| `eval_runs` | id, dataset_id, status, scorer, created_by | |
| `eval_variants` | id, run_id, prompt_version_id, deployment_id | |
| `eval_results` | run_id, item_id, variant_id, output, score, latency_ms, cost_micro_inr, error | **unique (run_id, item_id, variant_id)** |
| `shadow_configs` | route_id, deployment_id, sample_rate | |
| `refresh_tokens` | id, user_id, family_id, token_hash, expires_at, used_at, revoked_at | |
| `audit_log` | id, actor, action, entity, entity_id, diff (JSONB), at | append-only |
| `outbox` | id, topic, payload (JSONB), created_at, processed_at | partial index on unprocessed |

Migrations: Alembic only; every migration reversible and reviewed.

### 6.2 ClickHouse (analytics)

Schema files live in `infra/clickhouse/*.sql`; every statement is idempotent and runs on each start (compose service `clickhouse-schema`).

- `traces` — `ReplacingMergeTree(ingested_at)`, `PARTITION BY toYYYYMM(ts)`, `ORDER BY (org_id, team_id, ts, trace_id)`, `TTL` 400 days, `non_replicated_deduplication_window` so a retried batch is not stored twice.
- `traces_minute_mv` → `traces_minute` (`AggregatingMergeTree`, same deduplication window): per minute × org × team × route × served provider × served model: requests, client errors (4xx), server errors (5xx), fallbacks, prompt and completion tokens, cost (sums), and `quantilesState(0.5, 0.95)(latency_ms)`. Exact cache hits and ₹ saved (`exact_hits`, `saved_micro_inr`) were added by `002_cache.sql`, which changes the view in place with `ALTER TABLE … MODIFY QUERY`; `003_guardrails.sql` adds `pii_counts`, `blocked_topic`, `schema_result` to `traces` and `pii_requests`, `blocked_requests`, `schema_repaired`, `schema_failed` to the rollup the same way; gateway overhead joins when the trace carries it.
- `shadow_results`, `ab_feedback`.

### 6.3 Redis keyspace

Two instances, split by **eviction policy** — the most important Redis decision in the design:

| Instance | Policy | Persistence | Holds |
|---|---|---|---|
| `redis-state` | `noeviction` | AOF everysec | rate limits, budgets, reservations, breakers, revocations, config projection, streams |
| `redis-cache` | `allkeys-lru` | none | exact and semantic cache |

Losing a cache entry is fine; silently evicting a budget counter is a money bug. Mixing them in one instance would force a bad compromise.

| Key (hash-tagged for cluster slots) | Type | TTL | Purpose |
|---|---|---|---|
| `cfg:team:{t}` | string (JSON, versioned) | none | team config projection |
| `cfg:catalog`, `cfg:prompt:{t}:{name}` | string (JSON) | none | catalog, prompt labels |
| `revoked:{t}:{jti}` | string | token remaining life | revocation |
| `rl:{t}:{key}` | string (TAT) | until the TAT passes (≤ 1 min) | GCRA |
| `budget:{t}:{period}` | hash (`spent_micro_inr`, `spent_tokens`) | period + 35 d | spend |
| `budget:{t}:{period}:resv` | hash, per-field `HEXPIRE` | per field 5 min | in-flight reservations |
| `cb:{p}` / `cb:{p}:win` / `cb:{p}:open` / `cb:{p}:probe` | hash (state) / hash (window) / string / string | 10 min / 31 s / cooldown / 10 s | breaker |
| `cooldown:{p}` | string | `Retry-After` | provider 429 cooldown |
| `stats:ttft:{deployment}` | string (EWMA) | 1 h | fastest routing |
| `cache:x:{t}:{hash}` | string | route TTL | exact cache (redis-cache) |
| `cache:m:{t}:<sha256>` | JSON (vector, answer) | route TTL | semantic cache (redis-cache) |
| `stream:traces`, `stream:shadow`, `stream:eval` (+ `:dlq`) | stream, consumer group per worker type (`trace-writers`) | `MAXLEN ~` (1M traces, 100k dead letters) | queues |
| `login:{ip}` | string | 15 min | admin login throttling |

Because all per-team keys share the hash tag `{t}`, the preflight Lua script touches one cluster slot and stays atomic when we shard by team (§8).

---

## 7. Security architecture

- **Transport:** TLS 1.2+ (TLS 1.3 preferred) at Caddy with automatic certificates; HSTS. Internal traffic on a private Docker network; only Caddy publishes ports.
- **CORS:**
  - Gateway `/v1/*`: **no CORS headers at all** — it is server-to-server; browsers must never hold team keys. Pre-flight requests have no route (405) and get no CORS headers.
  - Control plane `/api/*`: exact allow-list of the admin UI origin(s) from config, `allow_credentials=true`, explicit methods and headers, never `*`.
  - Test hooks `/api/eval/*`: no CORS; mounted only when the env flag is on; a loud startup warning is logged when enabled.
- **Security headers** (control plane + UI): `Content-Security-Policy` (no inline scripts), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `frame-ancestors 'none'`, `Permissions-Policy`.
- **AuthN/AuthZ:** §5.6. Every control-plane handler resolves the caller's org/team from the token and filters queries by it; IDs in URLs are always checked against that scope (no IDOR).
- **Input limits:** max body 10 MB (images), max messages 500, max tools 128, `max_tokens` capped by policy, JSON depth limit; Pydantic strict models.
- **Secrets:** provider keys and signing keys from environment/secret manager only, loaded at startup, never logged, never stored in Postgres, never returned by any API. Signing keys rotated via `kid`.
- **Injection:** SQLAlchemy bound parameters only; ClickHouse parameterised queries; no string-built SQL. Prompt templates are plain substitution, no template engine execution.
- **SSRF:** provider base URLs come from server config only; no user-supplied URLs are fetched.
- **Abuse:** login rate limiting and lockout; request rate limits; body size limits at Caddy and app.
- **PII:** redacted before provider, cache, trace and logs (§5.9); content capture off by default.
- **Supply chain:** pinned lockfiles (`uv.lock`, `pnpm-lock.yaml`), Dependabot, `pip-audit`, image scanning (Trivy), non-root slim images, read-only root FS.
- **Audit:** every admin mutation recorded in `audit_log`.

Reference checklist: OWASP API Security Top 10.

---

## 8. Scaling, and what breaks first at 10x

Current target: 40 teams, design load ~200 req/s peak, 50+ concurrent streams per replica.

| Order | What breaks at 10x | Why | Fix |
|---|---|---|---|
| 1 | **Provider rate limits (TPM/RPM on our accounts)** | All 40 teams now share our provider accounts; 10x traffic hits provider quotas before our own code | Multiple provider keys/accounts per provider with key pooling, per-provider concurrency caps, more providers in each tier, cache hit rate up, budget-aware shedding of low-priority routes |
| 2 | **Single Redis-state instance** | Every request runs ~3 Redis commands + a Lua script; a single-threaded Redis tops out around 100k simple ops/s, and Lua scripts are heavier | Redis Cluster sharded by team (keys already hash-tagged `{team}`), read replicas for config; one hot team can additionally use **local budget leasing** (each replica leases a slice of budget and settles in batches) |
| 3 | **Embedding server CPU** | Every stored answer embeds its question once, in the background | Scale TEI replicas or move to GPU; a backlog only costs hits, never latency |
| 4 | **Gateway CPU on JSON/stream handling** | Python per-chunk work | Stateless → add replicas behind Caddy/LB; profile before rewriting anything |
| 5 | Trace ingestion | ClickHouse handles millions of rows/s in batches; the risk is the Redis stream backlog if workers stall | More trace workers (consumer group scales linearly), alert on lag, `MAXLEN` protects Redis |

Postgres is **not** on the list: it is off the hot path.

---

## 9. Failure modes and degradation

| Dependency down | Behaviour |
|---|---|
| One provider | Breaker opens, traffic flows to the same tier elsewhere; dashboard + alert |
| All providers for a tier | Fall back to adjacent tier if policy allows, else 503 `all_providers_unavailable` |
| `redis-cache` | Cache skipped (miss), requests continue; alert |
| TEI | Semantic cache and embedding topic check skipped; keyword topic check still applies; alert |
| `redis-state` | **Rate limits fail open** (no in-memory limiter: it would be inexact across replicas and is shared state in a process). **Budgets fail open for at most 60 s** per replica, then teams with a budget get 503 `state_store_unavailable` with `Retry-After: 1` until Redis answers again; teams without a budget keep being served. Settlement is retried once, then dropped and logged. Traces are dropped and logged; config is served from the in-process cache. Availability wins for short blips, money wins for outages |
| Postgres | Gateway unaffected (config in Redis + memory); admin UI read-only/unavailable |
| ClickHouse | The trace worker retries the same batch with backoff; events wait in the stream (capped at about 1M, oldest dropped past it) and drain on recovery; dashboard stale |
| Trace / eval / shadow worker | Backlog grows, no user impact; alerts on lag |

---

## 10. Walkthrough answers (short form)

**Where does the hot path end?** At the flush of the last byte (`[DONE]`) to the client. Before it: JWT check, in-memory config, PII redaction, one pipelined Redis round trip, an embedding when a likely cached answer exists, the provider call. After it, in the background: budget settlement, breaker/latency update, cache write and a trace `XADD`, all bounded by timeouts and allowed to fail. Persistence and analytics happen in separate worker processes.

**How does the circuit breaker open and close?** Shared state in Redis per provider. It counts outcomes in per-second buckets over 30 s; it opens at ≥ 50% failures with at least 10 calls, or 5 failures in a row. "Open" is a key with a TTL equal to the cooldown, so when it expires the breaker is half-open without any timer. In half-open, one request at a time wins a `SET NX` probe slot; 3 successes close it, and one failure re-opens it with double the cooldown (max 5 min). 429s cause a short cooldown instead of tripping it; client errors and chaos-injected failures don't count.

**How do you stop the cache from serving a wrong answer?** The team, conversation, prompt version and settings are part of the key; the same telling words in the same order, because look-alikes score up to 0.9996 with the model; a similarity threshold on the full wording; no caching of tool calls, high-temperature, truncated, error or schema-invalid outputs; TTLs; and a per-request and per-route bypass.

**What breaks first at 10x?** Provider quotas on our shared accounts, then the single Redis-state node. Both are handled by key pooling and more providers, then Redis Cluster sharded by team (keys are already hash-tagged), with budget leasing for hot teams. Postgres is off the hot path, so it doesn't break.
