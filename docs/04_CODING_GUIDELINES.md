# 04 — Coding Guidelines

These rules apply to every line of code in this repository: Python services, Lua scripts, SQL, ClickHouse schemas, TypeScript, Docker and CI files, and tests. They are mandatory. If a rule blocks a good solution, change the rule in a reviewed pull request — do not quietly break it.

**Core rule:** write code that is **correct first, simple second, efficient third, and optimised only where measurement justifies it.**

---

## 1. Goals

- Clean, readable, maintainable code.
- Python conventions (PEP 8, type hints) and the conventions of each framework we use.
- Simple solutions over unnecessary abstraction.
- Efficient in time, memory, database queries and network usage.
- No N+1 queries; batch operations by default.
- OOP and SOLID where they give practical value — not as decoration.
- Each technology does its own job (see `03_TECH_STACK.md` §2).
- Production and SaaS grade: secure by default, multi-tenant safe, observable, tested.
- No dead code, no duplication, no debugging artifacts in production code.

---

## 2. General principles

### 2.1 Keep code simple

Prefer the simplest implementation that correctly solves the problem. Do not add:

- abstractions with a single implementation and no test or boundary reason;
- unused helpers, wrapper methods that add nothing, or parameters "for later";
- premature generalisation or plugin systems nobody asked for;
- complex patterns for simple requirements;
- duplicated logic.

Another engineer must understand the code without reverse-engineering it.

### 2.2 Follow the frameworks, don't fight them

Use FastAPI dependencies, Pydantic models, SQLAlchemy 2.0 typed mappings, Alembic migrations, Redis native data structures and Lua scripts, ClickHouse materialized views — instead of re-implementing them.

### 2.3 Do not optimize blindly

Optimization should preserve correctness and maintainability.

When performance matters:

1. Identify the bottleneck.
2. Measure it.
3. Determine whether the problem is CPU, memory, database, network, or ORM related.
4. Optimize the actual bottleneck.
5. Verify the improvement.

Do not introduce complicated optimizations without a measurable reason. Measurement tools: `py-spy` (CPU), `tracemalloc` / `memray` (memory), SQLAlchemy echo + `EXPLAIN ANALYZE` (database), Prometheus histograms (latency), k6 (load).

### 2.4 Right tool, right place

Before writing logic, ask "which component owns this?" (`03_TECH_STACK.md` §2).

- Counters, rate limits, TTL expiry, queues, locks, pub/sub, vector KNN → **Redis**.
- Truth, relations, constraints, transactional writes, relational aggregation → **Postgres**.
- Event history, percentiles, time-series aggregation, retention → **ClickHouse**.
- Embeddings → **TEI**.
- TLS, compression, routing, body limits → **Caddy**.
- Request orchestration and business decisions → **Python**.

Forbidden in Python API processes:

- `while True: ... await asyncio.sleep(...)` loops that poll, expire, or sweep state a store can manage itself (use key TTL, `HEXPIRE`, blocking `XREADGROUP`, pub/sub).
- In-memory rate limiters, counters or breakers that must be shared across replicas.
- In-memory queues as a substitute for a durable stream.
- Computing percentiles, group-bys or sums in Python over rows a database could aggregate.

---

## 3. Python style

### 3.1 PEP 8, enforced by tools

- `ruff format` (formatting) and `ruff check` (lint) must pass; configuration lives in the root `pyproject.toml`. Line length 100.
- Enabled rule sets include: `E`, `F`, `W`, `I` (imports), `N` (naming), `UP` (modern syntax), `B` (bugbear), `SIM`, `C4`, `RET`, `PTH`, `ASYNC` (blocking calls in async), `S` (bandit security), `PERF`, `RUF`, `T20` (no `print`), `ERA` (no commented-out code).
- 4-space indentation, one statement per line, meaningful names.

```python
# Avoid
x = 10
y = 20
z = x + y

# Prefer
base_amount = 10
tax_amount = 20
total_amount = base_amount + tax_amount
```

### 3.2 Type hints — everywhere

- `mypy --strict` must pass for all services and libs.
- Public functions, methods and class attributes are fully annotated. No bare `Any` unless at a genuine dynamic boundary (raw provider JSON), and then narrowed immediately with a Pydantic model or `TypedDict`.
- Use modern syntax: `list[str]`, `X | None`, `type` aliases, `Self`.

### 3.3 Imports

Order (ruff `I` enforces it):

1. Standard library.
2. Third-party.
3. First-party shared (`tomato_common`).
4. Local package.

```python
import asyncio
from collections.abc import AsyncIterator

import httpx
import orjson

from tomato_common.money import MicroInr

from .base import ProviderAdapter
```

No unused imports, no wildcard imports, no imports inside functions except to break a real cycle (document why).

### 3.4 Boolean and control-flow readability

```python
if team and team.is_active:
    ...
```

Not `if team.is_active is True:`. Prefer early returns over deep nesting. Avoid clever one-liners that hide branches.

---

## 4. Naming conventions

| Kind | Style | Example |
|---|---|---|
| Variables, functions, methods, modules | `snake_case` | `remaining_budget`, `settle_usage()` |
| Classes | `PascalCase` | `AnthropicAdapter`, `CircuitBreaker` |
| Constants | `UPPER_SNAKE_CASE` | `DEFAULT_TTFT_TIMEOUT_MS` |
| Private helpers | leading `_` | `_classify_error()` |
| Booleans | `is_`, `has_`, `can_`, `allow_`, `should_` | `is_streaming`, `has_tools` |
| Units in names when not obvious | suffix | `timeout_ms`, `cost_micro_inr`, `ttl_s` |
| Postgres tables | plural `snake_case` | `api_keys`, `prompt_versions` |
| Postgres columns | `snake_case`, FK `<entity>_id` | `team_id`, `created_at` |
| Redis keys | `namespace:{hashtag}:part` | `budget:{team_42}:2026-12` |
| Lua scripts | verb_noun | `reserve_budget.lua` |
| TypeScript components | `PascalCase`; hooks `useX` | `BudgetCard`, `useTeams` |

Names describe purpose: `calculate_request_cost()`, not `calc()`; `deployment`, not `dep`. Universally known abbreviations (`id`, `url`, `http`, `jwt`, `ttl`, `pii`) are fine.

Method names describe an action: `resolve_route()`, `reserve_budget()`, `record_outcome()`, `build_trace_event()`.

---

## 5. Comments

### 5.1 Comments explain complexity and *why*, never *what* or *when*

Write a comment only when the code cannot say it itself: a non-obvious algorithm, a concurrency or ordering constraint, a protocol quirk, a deliberate trade-off.

```python
# Bad: restates the code
# Set the team id
event.team_id = team_id

# Bad: history, dates, authors, tickets — that is what git is for
# Added on 2026-12-21 by Amit for the budget fix

# Good: explains a constraint that the code alone cannot show
# Fallback is only possible before the first chunk reaches the client;
# after that the response is committed and a failure must end the stream.
if first_chunk_sent:
    ...

# Good: explains an algorithm choice and its complexity
# GCRA stores one timestamp per key: O(1) time and memory, exact, and burst-safe,
# unlike a fixed window (2x bursts at edges) or a sliding log (O(rpm) memory).
```

### 5.2 One line by default

Use one-line comments whenever possible. Multi-line comments only for complex business rules, non-obvious technical limits, protocol behaviour, or algorithm explanations.

### 5.3 Docstrings

- Public classes and public functions in `tomato_common` and service boundaries (adapters, repositories, services) get a short docstring: one summary line, then — only if needed — arguments/returns/raises that are not obvious from types.
- Do not write docstrings that repeat the function name.

### 5.4 Forbidden in comments and code

- Dates, author names, "changed by", changelog notes, ticket chatter.
- `TODO` without an issue link (prefer: open an issue, no comment).
- Commented-out code.
- Any mention of AI assistants or code generation tools.

---

## 6. Object-oriented design — where it earns its place

Use classes when they hold **state + behaviour that belong together** or define a **real boundary with more than one implementation**. Use plain functions for stateless transformations.

### 6.1 Where OOP is the right tool here

| Class | Why it is a class |
|---|---|
| `ProviderAdapter` + `OpenAICompatibleAdapter`, `AnthropicAdapter` | real polymorphism: routing/retry/streaming code is written once against the interface (Strategy) |
| `RoutingStrategy` implementations (`Cheapest`, `Fastest`, `BestQuality`, `Weighted`) | interchangeable behaviour chosen by config |
| `CircuitBreakerClient`, `BudgetLimiter`, `RateLimiter` | wrap a Redis client + loaded Lua scripts + config |
| `PiiRedactor` | compiled pattern + placeholder state per call |
| Repositories (`TeamRepository`, `PromptRepository`, …) | encapsulate queries for one aggregate |
| Services (`TeamService.create_team_with_key`, `PromptService.promote`) | encapsulate one business operation across repositories |
| `StreamConsumer` base for trace/eval/shadow workers | shared read/ack/claim/DLQ logic, distinct `handle_batch` |
| Value objects (`MicroInr`, `TokenUsage`, `RoutePolicy`) | frozen dataclasses / Pydantic models with validation |

### 6.2 Where it is not

- No class with only `__init__` and one method — that is a function.
- No inheritance to reuse a few lines — use composition or a function.
- No interfaces (`Protocol`/ABC) with exactly one implementation unless it is a deliberate test or deployment boundary (e.g. the provider adapter's mock).
- No dependency-injection frameworks; FastAPI dependencies + constructor arguments are enough.

### 6.3 Encapsulation

Keep behaviour with the data it belongs to: budget arithmetic in the budget module, breaker transitions in the breaker module. Do not scatter one concept across "utils".

### 6.4 Immutability

Config, policies, catalog entries and value objects are immutable (`@dataclass(frozen=True, slots=True)` or Pydantic `frozen=True`). A config change produces a new object; it is never mutated in place on the hot path (safe under concurrency, cheap to share).

---

## 7. SOLID — applied practically

### 7.1 In application code

- **S — Single responsibility:** a function validates, *or* persists, *or* calls a provider, *or* formats a response. The chat-completions handler orchestrates small steps; it does not contain them.

```python
async def create_chat_completion(request: ChatRequest, ctx: RequestContext) -> Response:
    prepared = await prepare_request(request, ctx)  # guardrails, prompt, cache key
    if cached := await cache.lookup(prepared):
        return respond_from_cache(cached, prepared)
    result = await router.execute(prepared)  # routing + resilience
    return respond(result, prepared)
```

- **O — Open/closed:** adding a provider with an OpenAI-compatible API is a catalog row; adding a new wire format is one new adapter class. Neither touches routing or resilience code.
- **L — Liskov:** every adapter honours the same contract — same chunk format, same error classes, same usage semantics. Adapter tests run one shared contract test suite against every adapter.
- **I — Interface segregation:** small interfaces. The router needs `iter_stream` and `classify_error`; it does not see HTTP details.
- **D — Dependency inversion:** business code depends on the adapter interface and on repository methods, not on `httpx` or SQL details. Wire concrete objects at startup (app lifespan), pass them in. No global singletons except the app state created in lifespan.

### 7.2 SOLID for the database layer

| Principle | Database rule |
|---|---|
| **Single responsibility** | One table = one concept (3NF). One repository per aggregate (`TeamRepository` owns `teams` + `api_keys` metadata; it does not query prompts). Migrations do one logical change each. |
| **Open/closed** | Extend by adding rows, tables or nullable/defaulted columns — not by rewriting existing columns. New providers, models, routes and labels are data, not schema changes. Prompt versions are append-only. |
| **Liskov** | Any repository method returning a domain object returns a fully valid one (constraints guarantee it). Soft-deleted/archived records never leak into normal queries (filter in the repository, not in every caller). |
| **Interface segregation** | Repositories expose intention-revealing methods (`get_active_keys_for_team`, `promote_label`), not a generic `query(**filters)` that leaks the schema to callers. Read models for dashboards are separate query functions, not methods bolted onto write repositories. |
| **Dependency inversion** | Services depend on repository methods; only repositories know SQLAlchemy. Tests of services use the real database through testcontainers (no mocked ORM). |

Plus database integrity rules:

- **Constraints in the database, not only in Python:** `NOT NULL`, `UNIQUE`, `FOREIGN KEY ... ON DELETE` chosen deliberately, `CHECK (cost_micro_inr >= 0)`, enum-like `CHECK` or native enums.
- **Append-only where history matters:** `prompt_versions`, `audit_log`, `eval_results` are never updated in place (except idempotent upsert of the same key).
- **Money:** `BIGINT` micro-INR; prices `NUMERIC`. Never `FLOAT`/`REAL` for money.
- **Time:** `TIMESTAMPTZ`, stored in UTC.
- **IDs:** UUIDv7 (time-ordered, index friendly) for public IDs.
- **Migrations:** Alembic only; reversible; reviewed; data migrations batched; no table rewrites on large tables without a plan.

---

## 8. Database performance

### 8.1 No N+1 queries

Never run a query inside a loop when the data can be fetched in one query.

```python
# Bad: one query per team (N+1)
teams = await team_repo.list_for_org(org_id)
for team in teams:
    budget = await budget_repo.get_for_team(team.id)

# Good: one query with eager loading
stmt = select(Team).where(Team.org_id == org_id).options(selectinload(Team.budget))
teams = (await session.scalars(stmt)).all()
```

- All relationships are declared `lazy="raise"`; loading must be explicit with `selectinload` / `joinedload`. An accidental lazy load raises in tests.
- A test helper counts SQL statements for key endpoints (`assert_query_count(n)`); list endpoints must run a constant number of queries regardless of row count.

### 8.2 Batch operations

```python
# Bad: one INSERT per row
for item in items:
    session.add(DatasetItem(**item))
    await session.flush()

# Good: one multi-row INSERT
await session.execute(insert(DatasetItem), items)
```

- Bulk inserts: `insert(...)` with a list of dicts (executemany) or `COPY` for very large imports.
- Bulk updates: one `UPDATE ... WHERE id = ANY(:ids)` instead of a loop.
- Upserts: `INSERT ... ON CONFLICT ... DO UPDATE` (idempotent workers).
- Redis: pipeline independent commands; use Lua for dependent ones; `MGET`/`HMGET` over loops of `GET`.
- ClickHouse: insert in batches (≥ 1 000 rows or 1 s), never row by row.
- External APIs: batch embeddings (TEI accepts lists) when embedding several texts.

### 8.3 Let the database filter and aggregate

```python
# Bad: load everything, filter and sum in Python
runs = (await session.scalars(select(EvalResult))).all()
total = sum(r.cost_micro_inr for r in runs if r.run_id == run_id)

# Good: database does it
stmt = select(func.sum(EvalResult.cost_micro_inr)).where(EvalResult.run_id == run_id)
total = await session.scalar(stmt)
```

- `LIMIT 1` / `.first()` when one row is needed; `count()` queries instead of `len(all_rows)`; `exists()` for existence checks.
- Select only needed columns for list views and exports.
- Pagination is **keyset** (`WHERE (created_at, id) < (:c, :i) ORDER BY ... LIMIT n`) for large tables; offset pagination only for admin lists that show page numbers. Those count off the skipped rows in an index alone (`WHERE id IN (SELECT id ... LIMIT n OFFSET m)`).

### 8.4 Indexes

Add an index for columns used in frequent filters, joins, sorts and uniqueness — **justified by a real query** (link the query in the migration's docstring). Indexes cost writes and storage; do not add them blindly. Use partial indexes where they fit (`WHERE processed_at IS NULL` on `outbox`).

### 8.5 Raw SQL

Allowed only when the ORM cannot express it efficiently (complex aggregations, `COPY`, ClickHouse queries). Always parameterised, isolated in the repository/analytics module, and documented. **Never** build SQL by string concatenation or f-strings with user-controlled values.

### 8.6 Transactions

- One transaction per business operation (unit of work), kept short — no network calls to providers inside an open transaction.
- Use the transactional outbox for anything that must happen after commit (Redis projection, events).
- Use database constraints and `SELECT ... FOR UPDATE` / `ON CONFLICT` for concurrency, never "check then write" in Python.

---

## 9. Redis rules

- **Atomic multi-step logic goes in Lua** (check-and-reserve, GCRA, breaker transitions). Scripts are short, deterministic, loaded at startup, and tested with a real Redis.
- **Every key that is not permanent configuration has a TTL.** A key without TTL needs a reason in the code that creates it.
- **Hash tags** `{team}` for per-team keys so a script's keys share one cluster slot.
- Respect the instance split: state never goes into `redis-cache`; cache never goes into `redis-state`.
- No `KEYS`, no `FLUSHALL` in code, no unbounded `LRANGE`/`HGETALL` on keys that can grow; streams always trimmed with `MAXLEN ~`.
- Pipeline independent commands; one round trip per request phase is the target on the hot path.
- Every Redis call on the hot path has a timeout and a documented failure behaviour (fail-open or fail-closed).

---

## 10. Time and space complexity

### 10.1 Time

- Hot-path work is O(size of the request) or better; nothing on the hot path scales with the number of teams, keys, prompts or cache entries.
- Use dicts/sets for repeated lookups; never nested loops for matching.

```python
# Bad: O(n × m)
for result in results:
    for variant in variants:
        if result.variant_id == variant.id:
            ...

# Good: O(n + m)
variants_by_id = {variant.id: variant for variant in variants}
for result in results:
    variant = variants_by_id[result.variant_id]
```

- One pass where one pass is enough (PII redaction: one combined regex; topics: one Aho–Corasick scan).
- Compile once, reuse many times: regexes at module load, JSON-schema validators cached by schema hash, Lua scripts loaded once, Aho–Corasick automaton built once per config version.
- Do not sacrifice readability for theoretical gains on small data.

### 10.2 Space

- **Stream, don't buffer:** provider streams are forwarded chunk by chunk; the full response is accumulated only when needed (usage, cache write, schema validation) and then once.
- Do not copy message lists needlessly; build new objects only where you transform them.
- Use generators / async iterators for large exports and dataset imports; process in batches.
- Bound every in-memory structure (config cache size, per-request buffers, LRU caches with `maxsize`).

---

## 11. Async and concurrency

- No blocking calls in async code: no `requests`, no `time.sleep`, no sync DB drivers, no heavy CPU work in the event loop (ruff `ASYNC` rules enforce part of this).
- Every `await` on the network has a timeout (directly or via the client's configured timeout).
- Use `asyncio.TaskGroup` for concurrent sub-tasks so failures and cancellation propagate; no fire-and-forget tasks without a reference and an error handler (post-response background tasks are registered and their exceptions logged).
- Propagate cancellation: client disconnect cancels the provider request.
- Bound concurrency with semaphores per provider and per worker; never spawn unbounded tasks from external input.
- Never assume two requests cannot run the same code at the same time: shared state changes are atomic in Redis or transactional in Postgres.
- Graceful shutdown: stop accepting, let in-flight streams finish up to a deadline, flush background tasks, close clients.

---

## 12. Network best practices

- **Connection reuse:** one long-lived `httpx.AsyncClient` per provider per process, keep-alive, HTTP/2 where supported; one Redis and one DB pool per process. Never create a client per request.
- **Timeouts everywhere:** connect, read, write, pool acquire, plus an overall deadline per request. No unlimited waits.
- **Retries:** only for retryable errors (§`01_ARCHITECTURE` 5.5), exponential backoff with full jitter, capped, bounded by the remaining deadline, honour `Retry-After`. Never stack retries (no SDK-level retries under ours).
- **Deadline propagation:** pass the remaining time down; don't start an attempt that cannot finish in time.
- **Streaming hygiene:** SSE with `Cache-Control: no-cache`, no compression on stream routes, proxy buffering off, heartbeat comments every 15 s, flush per event.
- **Payload size:** request body limits at Caddy and app; responses not padded with unused fields; JSON via orjson.
- **Compression:** gzip/zstd for JSON APIs and UI assets; never on SSE.
- **Idempotency:** control-plane `POST`s that create resources accept an `Idempotency-Key` header; refund tool uses idempotency keys.
- **Backpressure / load shedding:** if a replica's in-flight count exceeds its limit, return `503` with `Retry-After` early instead of degrading everyone.
- **Health:** `/healthz` (process alive) and `/readyz` (dependencies reachable) are cheap and separate.

---

## 13. Security

Security is part of correctness.

### 13.1 Authentication — stateless JWT

- Algorithms are pinned (`algorithms=["EdDSA"]`); `none` and symmetric algorithms are rejected. Validate `exp`, `nbf`, `iat`, `iss`, `aud` every time, with small clock skew.
- Keys are identified by `kid`; rotation supported without downtime. Private signing keys exist only in the control plane.
- Access tokens short-lived (15 min); refresh tokens rotating, `HttpOnly; Secure; SameSite=Strict`, stored hashed, reuse detection.
- Team API keys: JWT with `tmt_live_` prefix; shown once; never stored; revocation via Redis with TTL.
- Never put mutable authorisation data (limits, budgets, roles that change often) inside long-lived tokens.

### 13.2 Authorization

- Enforced on the server for every request; the UI hiding a button is not access control.
- Every query is scoped by the caller's org/team; every ID in a path is checked against that scope (no IDOR).
- Least privilege: services get only the DB/Redis permissions they need; MCP server is read-only.

### 13.3 CORS and headers

- Gateway `/v1/*`: no CORS (server-to-server only).
- Control plane: explicit origin allow-list from config, explicit methods/headers, credentials only for the UI origin, never `*` with credentials.
- Security headers on UI/API: CSP, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `frame-ancestors 'none'`, HSTS.

### 13.4 Never trust input

Validate every value from bodies, headers, query strings, files and **LLM tool-call arguments** server-side: types, ranges, sizes, allowed values, ownership. Pydantic models with strict types and explicit limits (`max_length`, `ge/le`).

### 13.5 Secrets and sensitive data

- Secrets only from environment / secret manager; never in code, git, DB, logs, error messages or traces.
- PII redacted before provider calls, cache, traces and logs.
- Error responses never contain stack traces, SQL, internal hostnames or provider keys.

### 13.6 Test hooks

Mounted only when `TOMATO_TEST_HOOKS_ENABLED=true`; otherwise the routes do not exist (404). A loud warning is logged at startup when enabled.

---

## 14. API design

- Gateway: OpenAI-compatible shapes are the contract; Tomato additions only via headers or clearly namespaced body fields (`tomato_*`).
- Control plane: REST, plural nouns (`/api/v1/teams/{team_id}/keys`), correct status codes (`201` create, `204` delete, `404` not in your scope, `409` conflict, `422` validation).
- Errors: one consistent envelope with a stable machine-readable `code` and a human message.
- Pagination: cursor-based for large lists.
- Versioned control-plane API (`/api/v1`); breaking changes need a new version.
- OpenAPI docs generated by FastAPI, reviewed for accuracy; the Postman contract collection is kept in sync.

---

## 15. Error handling

- Catch exceptions only where you can handle them meaningfully. Never `except Exception: pass`.
- Use domain exceptions (`BudgetExceeded`, `RateLimited`, `ProviderUnavailable`, `SchemaValidationFailed`) mapped to HTTP responses in **one** exception-handler layer per service.
- Don't use exceptions for normal control flow (a cache miss is a return value, not an exception).
- Log technical details server-side with the `trace_id`; return a safe message to the client.
- Background tasks and workers log and count their failures; a failing message goes to the DLQ instead of looping forever.

---

## 16. Logging and observability

- `structlog` JSON logging; no `print()` (ruff `T20`).
- Every log line in request scope carries `trace_id`, `team`, `route`.
- Levels: `debug` for development detail (off in production), `info` for business events, `warning` for degraded behaviour (fallback, fail-open), `error` for failures needing attention.
- Never log: tokens, API keys, passwords, provider keys, raw prompts or responses (only redacted, and only when content capture is enabled), PII.
- No temporary debug logs in committed code.
- Metrics for every important behaviour (requests, errors, latency, cache, breaker, budget rejections, queue lag); a new feature is not done without its metric.

---

## 17. Testing

### 17.1 Principles

- **Every business rule has a test that names it.** The edge-case catalogue in `02_IMPLEMENTATION_PLAN.md` §3 is the minimum.
- Test behaviour, not implementation details.
- Deterministic and isolated: injectable clock (time-machine), fixed random seeds, no real provider calls in CI (respx / mock provider), each test cleans its own data.
- Use **real** Postgres, Redis 8 and ClickHouse via testcontainers for integration tests. Do not mock the database or Redis — Lua scripts and SQL must be tested against the real engine.
- Never disable or weaken a test because it exposes a real bug.

### 17.2 Levels

| Level | Scope | Tools |
|---|---|---|
| Unit | pure logic: redaction, money, GCRA math, strategies, translation, scorers | pytest, hypothesis |
| Integration | one service + real stores: Lua scripts, repositories, workers, adapters against recorded streams | testcontainers, respx |
| Contract | public API vs the grader contract and OpenAI SDK parsing | Postman CLI, OpenAI SDK in pytest |
| End-to-end | full compose stack: agent conversation, chaos, budgets, traces visible | pytest against compose |
| Load | 50 concurrent streams, overhead p95 | k6 |
| UI | components, critical flows | Vitest, Playwright |

### 17.3 Conventions

- File `test_<module>.py`; test name `test_<behaviour>_<condition>_<expected>`.
- Arrange–Act–Assert layout; one behaviour per test; parametrise variants instead of copy-pasting.
- Golden files for provider stream translation (recorded real streams, PII-free).
- Coverage is a signal, not a goal: business-logic modules (limits, routing, resilience, guardrails, cache, money) must be ≥ 90% branch coverage; CI fails below it.

---

## 18. Dead code and duplication

Remove before merge:

- unused imports, variables, functions, classes, files, routes, Lua scripts, CSS, components;
- unreachable code; commented-out code; old implementations kept "just in case";
- temporary debug code (`print`, `breakpoint()`, `console.log`, `debugger`);
- compatibility code that is no longer needed.

Git is the history; comments are not an archive.

Duplication: extract shared logic when it is the **same business rule** in two places (e.g. cost calculation used by gateway and eval worker → `tomato_common.money`). Do not create tiny generic helpers to avoid repeating two simple lines. The goal is meaningful reuse, not zero duplication at any cost.

Shared code goes to `libs/tomato_common` only when **two or more services** actually use it.

---

## 19. Functions and methods

- Focused, predictable, easy to test, small enough to read without scrolling.
- One level of abstraction per function: the orchestrator calls steps; steps do the work.
- Pure functions where possible (inputs → outputs, no hidden I/O) — especially for money, routing decisions and redaction.
- Don't split every few lines into a function without a reason; a 30-line function that reads top to bottom is better than six 5-line ones that require jumping around.
- Avoid boolean flag parameters that switch behaviour; use two functions or an enum.

---

## 20. Configuration

- `pydantic-settings` per service; all config from environment variables with the `TOMATO_` prefix; validated at startup — **fail fast** on missing or invalid config.
- No hard-coded URLs, keys, model ids, prices or limits in code; defaults only for safe development values.
- Feature flags (`TOMATO_TEST_HOOKS_ENABLED`) default to **off**. Test-only code that must never run in production (the mock provider) lives in its own service and image instead of behind a flag.

---

## 21. TypeScript / Admin UI

- `strict` TypeScript; no `any` (use `unknown` and narrow); ESLint + Prettier clean.
- Server components for data fetching where possible; client components only for interactivity.
- TanStack Query for server state (caching, de-duplicated requests); no duplicate fetches of the same data.
- Access token in memory only; never `localStorage`/`sessionStorage` for tokens.
- Accessible components (labels, keyboard navigation, contrast); shadcn/ui primitives.
- No `console.log` in committed code; clean up subscriptions/effects.
- Mind bundle size: no heavy libraries for small needs; dynamic import for charts.

---

## 22. Docker and infrastructure

- Multi-stage builds, slim base images, pinned digests, **non-root user**, read-only root filesystem where possible, `HEALTHCHECK` defined.
- One process per container; scale by replicas.
- Resource limits (CPU/memory) set in compose for the live deployment.
- No secrets in images or compose files; use `.env` (git-ignored) or a secret manager. Commit `.env.example` only.

---

## 23. Git workflow and commit messages

- Branch per feature from `main`; pull request with CI green before merge; squash merge.
- Commit messages follow the Odoo style: a title line, a blank line, then a short body in plain words.

```text
[TAG][PART] component: short description

Before this commit, <what was missing or wrong, in plain words>.
After this commit, <what works now, and how it behaves>.
```

Tags:

- `[ADD]` add a new feature or component
- `[FIX]` fix a bug
- `[IMP]` improve existing behaviour or implementation
- `[REF]` refactor without behaviour change
- `[REM]` remove obsolete code or functionality
- `[MOV]` move or rename files/components
- `[PERF]` performance improvement (with measurement in the PR)
- `[TEST]` tests only
- `[DOC]` documentation only
- `[CI]` build/CI/deploy changes

Parts: `BASE` (foundations), `M1`–`M8`, `G1`–`G3`, `DELIVERY` — the requirement the change belongs to.

Components: `gateway`, `control_plane`, `workers`, `common`, `admin_ui`, `refund_agent`, `mock_provider`, `infra`, `docs`, `tools`.

```text
[ADD][M1] gateway: stream answers as server-sent events

Before this commit, the gateway could only return a whole answer at once.
After this commit, `stream: true` sends each piece as it arrives, in the OpenAI
format, ending with `data: [DONE]`.
```

Rules:

- Title: one line, under about 72 characters, specific and action-oriented. No vague titles (`update`, `fixes`, `wip`, `misc`).
- Body: plain, simple language; say what changed for a user of the platform, not how the diff looks. "Before this commit / After this commit" for features and fixes.
- One logical change per commit; a large part is split into several commits.
- **No AI attribution of any kind** — no `Co-authored-by` lines for AI assistants, no AI tool names in commits, code, comments or PRs.

---

## 24. Performance checklist (before a feature is "done")

- Any N+1 query? Any query or Redis call inside a loop?
- Can database/Redis/ClickHouse operations be batched or pipelined?
- Are unnecessary rows or columns loaded? Can filtering/aggregation happen in the database?
- Is anything on the hot path proportional to the number of teams/keys/cache entries?
- Is the full response buffered when it could be streamed?
- Are regexes, validators, scripts, automatons compiled once?
- Is there an unbounded structure, task spawn or queue?
- Does every network call have a timeout?
- Is work done in Python that the store does natively (TTL, counters, queues, percentiles)?
- Is the algorithm O(n²) or worse anywhere?
- Is this optimisation solving a **measured** bottleneck?

---

## 25. Code review checklist

**Correctness** — solves the actual requirement; contract (`00_PROBLEM_STATEMENT.md` §4) intact; edge cases handled and tested; concurrency safe; transactions correct.

**Readability** — clear names; simple control flow; comments only where complexity needs them.

**Design** — right component owns the logic (§2.4); OOP only where it earns its place; SOLID applied where useful; no unnecessary abstraction.

**Performance** — §24 checklist.

**Security** — input validated; auth and tenant scope enforced server-side; no secrets or PII in logs/errors; SQL parameterised; CORS and headers correct.

**Maintainability** — no duplication, dead code, unused imports, debug artifacts; tests describe behaviour; docs/ADRs updated when design changes.

---

## 26. Definition of Done

A change is ready for production only when:

- It follows PEP 8 (ruff clean) and passes `mypy --strict`.
- It follows these guidelines and the component boundaries.
- OOP and SOLID are applied where they add value, and nowhere else.
- No N+1 queries; batch operations used where appropriate; time and space complexity are reasonable.
- Security, authentication, tenant isolation and input validation are correct.
- Error handling is appropriate; failures of side systems degrade gracefully.
- Every business rule touched has a test; all test suites pass in CI.
- Metrics and logs exist for the new behaviour; no PII or secrets in them.
- No dead code, unused imports, debug statements, or unnecessary comments.
- No AI or code-generation references in code, comments or commit metadata.
- Commit messages follow §23.
- Docs/README/ADRs updated if behaviour or design changed.
- The implementation is as simple as reasonably possible.
