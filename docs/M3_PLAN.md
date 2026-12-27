# M3 — Budgets and Rate Limits: Build Plan

The detailed build plan for Phase 3 of `02_IMPLEMENTATION_PLAN.md`. The design is in `01_ARCHITECTURE.md` §5.7 (budgets, rate limits, usage accounting), §5.12 (trace pipeline) and §5.17 (error codes); this document turns it into concrete changes to the current code, in build order, with the tests that prove each step.

> **Brief:** per-team token and ₹ budgets, per-key requests per minute, clear 429s. Usage accounting matches provider token counts.

---

## 1. Goal and definition of done

**Goal:** no team can spend more than its budget or send more requests than its keys allow, a refused caller always learns why and when to retry, and every rupee we count matches what the provider will bill us.

**Done when** (from Phase 3 of the implementation plan):

1. A team created by the hook with `rpm: 2` gets **429 `rate_limit_exceeded` on the 3rd request** inside a minute, with `Retry-After` and `X-RateLimit-*` headers. A second key of the same team has its own counter.
2. A team created with a tiny `budget_inr` gets **429 `budget_exceeded`** once it is spent. **20 concurrent requests** against a small budget never overspend beyond the documented bound (§3, D8).
3. `usage` returned to the client equals what the provider reported, and the ₹ charged equals that usage × the deployment's prices, integer-exact.
4. Every request produces one trace event; trace rows appear in ClickHouse with tokens equal to provider `usage`; **stopping the trace worker does not affect requests**.
5. Every case in §3.3 of the implementation plan has a passing test. `ruff format --check`, `ruff check`, `mypy --strict` and the full test suite are green. Live verification with two gateway replicas passes (same approach as M1 and M2).

---

## 2. Starting point (what M1 and M2 already give us)

| Already built | Where |
|---|---|
| Hook accepts `rpm` and `budget_inr` and **stores** them: `api_keys.rpm_limit`, `budgets.limit_micro_inr` (also `limit_tokens`, unused) | control plane `api.py`, `models.py` |
| Prices in USD per million tokens + FX table; projected to the gateway as integer µ₹ per million tokens (`TokenPrices`) with ceiling-rounded `cost_micro_inr()` | `tomato_common.money`, control plane `projection.py` |
| Provider usage parsed for both wire formats, stream and non-stream (Anthropic `message_start` + `message_delta`; OpenAI final chunk, always requested) | `providers/*.py`, `schemas.TokenUsage` |
| Length-based prompt-token estimate | `routing.estimate_prompt_tokens` |
| Revocation check (one Redis `EXISTS`, fails open) | `auth.py` |
| Breaker/cooldown/TTFT read in one pipeline; background task runner | `breaker.py`, `background.py` |

| Missing (this plan) |
|---|
| Limits and budgets are not projected to the gateway, so nothing is enforced |
| GCRA rate limiter, budget reservation and settlement (Lua) |
| 429 bodies and `X-RateLimit-*` headers |
| Cost per request; usage for interrupted or abandoned streams |
| Anthropic cache-write tokens are priced as plain input (they cost 1.25× on Anthropic's bill) |
| `max_output_tokens` route cap (deferred from M2, D3) |
| Trace event, `stream:traces`, trace worker, ClickHouse |
| CLI to set a budget or a key's RPM |

---

## 3. Design decisions

Decisions already fixed by the architecture are not repeated here; these are the ones it leaves open, settled for implementation.

| # | Decision | Why |
|---|---|---|
| D1 | Limits travel inside the existing team config: `TeamConfig.key_rpm: dict[key_id, int]` (keys without a limit are absent) and `TeamConfig.budget: BudgetPolicy | None` (`limit_micro_inr`, `limit_tokens`, `strict`). Creating a key or changing a limit bumps the team version and republishes it. | Already in gateway memory, no extra read on the hot path, and a hook-created team is enforced on its very first request. Keys per team are few; a team with thousands of keys would move `key_rpm` to its own Redis key. |
| D2 | A key with no RPM limit is unlimited; a team default RPM arrives with the admin API (Phase 6). A team with no budget row is unlimited, but its spend is still counted (D9). | Matches the hook (`rpm` and `budget_inr` are optional); counting spend always means adding a budget mid-month is accurate at once. |
| D3 | **One preflight Lua script** (`preflight.lua`) does revocation + RPM + budget reservation. Its keys all carry the `{team}` hash tag: `revoked:{t}:{key}`, `rl:{t}:{key}`, `budget:{t}:{period}`, `budget:{t}:{period}:resv`. It runs in the **same pipeline** as the M2 breaker read, so the hot path keeps one Redis round trip. The separate `EXISTS` in `auth.py` is removed (auth keeps JWT verification and the team config lookup). | Architecture §4.1 step 7; closes the open note in M2 D11. One slot per script keeps it atomic under Redis Cluster. |
| D4 | Order inside the script: revoked → 401 `api_key_revoked`; RPM → 429 `rate_limit_exceeded`; budget → 429 `budget_exceeded`. **Nothing is written unless every check passes**: a refused request uses no RPM slot and reserves nothing. | `X-RateLimit-Remaining-Requests` stays honest, and a team that ran out of money is not also locked out of its rate limit when money is added. |
| D5 | GCRA with emission interval `T = 60 000 / rpm` ms and burst = `rpm` (`rpm: 2` → two requests at once, the third waits). Time comes from Redis `TIME`. The `rl:` key expires when its stored time passes (`PX`), so idle keys vanish. Every response from a limited key carries `X-RateLimit-Limit-Requests`, `X-RateLimit-Remaining-Requests`, `X-RateLimit-Reset-Requests`; a 429 adds `Retry-After` (whole seconds, rounded up). | Architecture §5.7; same header names as OpenAI, so the OpenAI SDK's own retry logic reads them. One clock for all replicas, as with the breaker (M2 D8). |
| D6 | Budget period = calendar month in **India Standard Time** (fixed UTC+05:30), key `budget:{t}:2026-12`. The period name is computed by the gateway from an injectable clock (so month rollover is tested with time-machine); the key expires 35 days after the month ends. | Tomato's finance month is Indian. IST has no daylight saving, so a fixed offset is exact. A few ms of clock skew at midnight on the 1st is harmless. |
| D7 | **Estimate** = estimated prompt tokens × highest input price + output cap × highest output price, over the request's eligible candidates (ranking changes the order, not the set, so this needs no breaker data). Output cap = the request's `max_completion_tokens`/`max_tokens`, else the route's new `max_output_tokens`, else the deployment's maximum. A request asking for more than the route's `max_output_tokens` is clamped to it. The token budget is reserved the same way (prompt estimate + output cap). | Architecture §5.7 and §5.4 (`max_output_tokens`, deferred from M2). Using the most expensive candidate means a fallback can never cost more than was reserved. |
| D8 | Reservation: **soft** (default) reserves `min(estimate, available)` and refuses only when `available ≤ 0`; **strict** (`budgets.strict`) reserves the full estimate or refuses. **Overshoot bound (soft):** total spend ≤ limit + the sum over in-flight requests of (actual cost − reserved amount). Each term is at most that request's own estimate, and it can only be positive for the requests that took the last slice of the budget. Strict mode overshoots only if the prompt-token estimate was too low. | Architecture §5.7. The bound is what the 20-concurrent-requests test asserts. |
| D9 | Reservations live in `budget:{t}:{period}:resv`, one field per request (`trace_id` → `"<µ₹> <tokens>"`), each with `HEXPIRE` 5 min, so a crashed replica's reservation disappears by itself. Available = limit − spent − Σ reservations (`HVALS`, O(in-flight requests of that team)). **Settle** (`settle_budget.lua`) deletes the field and adds the actual µ₹ and tokens to `spent_micro_inr` / `spent_tokens`; it runs for every request, with or without a budget. | Architecture §5.7; no sweeper. A request that outlives the 5-minute field TTL is still charged at settle; it was just unreserved for a while. |
| D10 | When settlement happens: in the background, after the last byte (non-stream: after the response; stream: when `relay_events` ends). It charges what was used and frees the reservation; a request that used no tokens (all attempts failed before output, 4xx from the provider, client left before the first chunk) settles at 0. | Architecture §4.1 step 12; the response never waits on accounting. |
| D11 | **Usage source:** always the provider's `usage`, per attempt; the client sees it unchanged. When there is no final usage (stream interrupted mid-way, or the client left mid-stream), completion tokens are estimated from the text already relayed (~4 characters per token), prompt tokens from the request, and the trace is marked `usage_estimated=true`. Failed attempts that report usage are charged too. | Architecture §5.7. A provider stops billing when we cancel, so text relayed so far is the best estimate available. |
| D12 | Anthropic cache writes get their own price: new catalog column `price_cache_write_usd_per_mtok` (defaults to the input price when null); `TokenUsage` gains `cache_write_tokens` (internal only; `prompt_tokens` stays as the OpenAI-shaped total). Cost = uncached input × input price + cache reads × cached price + cache writes × cache-write price + output × output price, ceiling-rounded once. | "Usage accounting matches the provider": without it, a prompt-cached Anthropic call is under-billed by 25 % of its cache-write tokens. |
| D13 | 429 bodies (architecture §5.7):<br>• `rate_limit_exceeded`: "Rate limit of 2 requests/min exceeded for this API key. Retry after 21s."<br>• `budget_exceeded`: names the limit, the month and the reset time, e.g. "Monthly budget of ₹5.00 for this team is used up (December 2026). It resets on 1 January 2027 at 00:00 IST." `Retry-After` is the number of seconds until then; the same applies to the token budget. `budget_inr: 0` makes every request 429 immediately. | Clear errors are part of the brief and of the 10 points for budgets and limits. |
| D14 | **Redis-state unreachable:** the preflight fails open (request served, nothing reserved, logged `limits_skipped`), as the revocation check does today. For teams **with a budget**, a replica that has seen preflight failing for more than `budget_fail_open_s` (default 60 s) switches to failing closed: 503 `state_store_unavailable` with `Retry-After: 1`. Settlement is retried once, then dropped and logged. The per-replica in-memory fallback rate limiter in architecture §9 is **not** built. | A short Redis blip must not take every team down; an outage must not turn into unlimited spending. An in-memory limiter is inexact across replicas and is the kind of shared state the guidelines forbid; RPM protects fairness, the budget protects money, so only the budget fails closed. Architecture §9 will be updated. |
| D15 | **Trace event:** one per request, including refused ones (401/429/4xx), built in the gateway from data it already has (route, strategy, `attempts[]`, served provider/model, usage, cost, `usage_estimated`, latency, TTFT, status, error code). The schema lives in `tomato_common` (the gateway writes it, the worker reads it). Fields for later phases (cache, guardrails, prompt version, A/B variant) are added as defaulted fields when those phases land. `XADD stream:traces MAXLEN ~ 1 000 000` runs in the background with a 50 ms timeout; failure drops the event and logs it. | Architecture §5.12. M2's `routing_finished` log line becomes the trace event. |
| D16 | **Trace worker:** new package `services/workers` with a `trace` entrypoint: consumer group `trace-writers`, `XREADGROUP COUNT 1000 BLOCK 1000`, one ClickHouse insert per batch, `XACK` only after the insert succeeds, `XAUTOCLAIM` for messages idle > 60 s, and after 5 deliveries a message moves to `stream:traces:dlq`. ClickHouse `traces` (`ReplacingMergeTree`, keyed by `trace_id`) and the per-minute rollup view `traces_minute` are created by a schema file in `infra/clickhouse`. | Architecture §5.12 and §6.2. Building the rollup now means M7 adds only the dashboard queries. |
| D17 | Control plane: migration `0003` adds `budgets.strict` and `deployments.price_cache_write_usd_per_mtok`. New CLI commands `tomato-control set-budget TEAM_ID [--inr N] [--tokens N] [--strict]`, `clear-budget TEAM_ID` and `set-key-rpm KEY_ID --rpm N|--none`; each republishes the team. HTTP admin endpoints come with the admin API (Phase 6). | Same pattern as M2's `set-route`; nothing extra on the hot path. |
| D18 | Metrics: Prometheus is not in the code yet (Phase 7). Until then each behaviour has a structured log event (`rate_limited`, `budget_exceeded`, `limits_skipped`, `trace_event_dropped`, `budget_settled`); Phase 7 turns them into counters (`budget_rejections_total`, `trace_events_dropped_total`, …). | Same as M2; it keeps one metrics change instead of half of one now. |

---

## 4. Build steps

Each step ends green (format, lint, types, tests) before the next starts.

### Step 1 — Config: limits, budgets, prices

- `tomato_common.projection`: `BudgetPolicy` (frozen; limits ≥ 0, at least one set); `TeamConfig.key_rpm` and `TeamConfig.budget` (defaults keep old Redis JSON readable); `RoutePolicy.max_output_tokens: int | None`.
- `tomato_common.money`: `TokenPrices.cache_write`; `cost_micro_inr` takes the cache-write count (D12).
- Control plane: migration `0003` (D17); repository loads keys' RPM and the budget with the team in a **fixed number of queries** for `publish_all` (no N+1); `team_config()` projects them; services + CLI `set-budget`, `clear-budget`, `set-key-rpm`; seed files get Anthropic cache-write prices.

**Tests:** hook with `rpm` and `budget_inr` → projected `key_rpm` and `budget`; hook without them → empty map / `None`; `set-budget` / `set-key-rpm` bump the version and republish; DB rejects negative limits and RPM ≤ 0; `publish_all` query count does not grow with teams; projection round-trip of old JSON without the new fields.

### Step 2 — Usage and cost

- `schemas.TokenUsage`: `cache_write_tokens`; Anthropic mapping fills it.
- `routing.py`: `estimate_reservation(request, candidates, policy) -> (µ₹, tokens)` (D7) and the output-cap clamp applied to the outgoing request.
- New `accounting.py`: `UsageMeter`, which follows one request: the served attempt's usage, the usage of failed attempts that report it, and the characters relayed so far (D11). It returns the final usage, the cost and `usage_estimated`.

**Tests:** cost equals usage × prices, integer-exact, ceiling-rounded once (hypothesis over token counts); cached tokens at the cached price and cache writes at the cache-write price; client sees provider usage unchanged (OpenAI and Anthropic, stream and non-stream); interrupted stream → estimated completion tokens from relayed text and `usage_estimated`; estimate picks the most expensive candidate; request `max_tokens` above the route cap is clamped; no cap anywhere → deployment maximum.

### Step 3 — Preflight: revocation, GCRA, reservation

- `redis_scripts/preflight.lua` (D3–D5, D8, D9): returns `{status, rpm_remaining, rpm_reset_ms, retry_after_ms, reserved_micro_inr, reserved_tokens}`.
- `redis_scripts/settle_budget.lua` (D9).
- New `limits.py`: `LimitsClient` wraps both scripts: `preflight(...)` adds the script call to a pipeline shared with `CircuitBreakerClient.read_health`; `settle(...)` runs as a background task. Holds the fail-open / fail-closed switch (D14).
- `auth.py`: drop the `EXISTS` revocation call (now in preflight).
- `errors.py`: `RateLimitExceededError`, `BudgetExceededError` (429, `Retry-After`, messages per D13).

**Tests (real Redis Lua):**
- RPM:
  - `rpm: N`: requests 1..N pass, N+1 → 429 with `Retry-After`; allowed again after the interval (`rpm: 60` so the test waits 1 s).
  - Two keys of the same team have separate counters.
  - A refused request uses no slot.
- Budget:
  - Refused when `spent + reserved ≥ limit`, with exact boundaries at limit − 1 µ₹, limit and limit + 1.
  - The token budget is enforced on its own, without the ₹ budget.
  - Soft reservation is `min(estimate, available)`; strict refuses when the estimate does not fit.
  - A reservation expires with its field TTL (crash case).
  - Settle charges the actual amount and frees the reservation.
- Revocation:
  - A revoked key → 401 and nothing written.
- Period:
  - Month rollover (time-machine) starts a fresh, empty period.
- Redis down:
  - Fails open; a team with a budget fails closed after `budget_fail_open_s`.

### Step 4 — Wiring into the request

- `api.py`: route → candidates set → estimate → **one pipeline** (preflight + breaker health) → rank → runner. Rate-limit headers on success and on 429. Settlement registered so it always runs: after the non-stream response, at the end of `relay_events`, and on every error path after a reservation was made (`try/finally` around the request; client disconnect included).
- `streaming.py`: `relay_events` feeds relayed text and the final usage to the `UsageMeter`; `log_finished` is replaced by settlement + trace (Step 5).

**Tests (integration, respx + real Redis):**
- RPM:
  - Hook-style team with `rpm: 2` → 429 on the 3rd request, with OpenAI-shaped body, `Retry-After` and `X-RateLimit-*`.
  - The headers are on successful responses too.
- Budget:
  - A tiny `budget_inr` → 200 until spent, then 429 `budget_exceeded` naming the month and reset.
  - `budget_inr: 0` → first request 429.
  - **20 concurrent requests** against a small budget → total spent ≤ limit + the D8 bound.
- Reservations released:
  - On provider failure.
  - On client disconnect before the first chunk and mid-stream.
  - On 400 from the provider.
- Charging:
  - A failed attempt that reported usage is charged.
  - The settled amount equals usage × prices.
- Contract unchanged:
  - Chaos and resilience suites from M2 still pass.

### Step 5 — Trace event and emitter

- `tomato_common.traces`: `TraceEvent` model (D15), encoded with orjson.
- `tracing.py` in the gateway: builds the event from the request context, the runner's `attempts[]` and the `UsageMeter`; `TraceEmitter.emit()` does `XADD … MAXLEN ~` in the background with a 50 ms timeout.
- Refused requests (401 / 429 / 4xx) also emit one event, from the exception handler.

**Tests:** one event per request for success, stream, 429, 400, provider failure and chaos fallback (`attempts[]` shows `chaos_failed`); tokens and cost in the event equal the provider usage; `XADD` failing or slow → response unaffected, `trace_event_dropped` logged; the stream stays capped.

### Step 6 — Trace worker and ClickHouse

- `services/workers` package (`tomato-workers trace`): `StreamConsumer` base (read, ack, claim, DLQ; reused later by the eval and shadow workers) and `TraceWriter` (`handle_batch` → one ClickHouse insert).
- `infra/clickhouse/001_traces.sql`: `traces` + `traces_minute` + materialised view (D16), applied at container start.
- Compose: `clickhouse` and `trace-worker` services; CI image matrix gains the workers image.

**Tests (real Redis + ClickHouse via testcontainers):**
- Writing:
  - A batch is inserted with one insert, then acked.
  - The same events delivered twice end up as one row per trace after dedup.
- Recovery:
  - Worker restart → pending messages are claimed and inserted once.
  - A poison message goes to the DLQ after 5 deliveries.
- Rollup:
  - `traces_minute` sums match the raw rows.
- Isolation from requests:
  - Worker stopped → the gateway keeps serving, and the stream grows within `MAXLEN`.

### Step 7 — End-to-end check and docs

- `tests/e2e/test_limits.py`: through the compose stack, against both gateway replicas:
  - Hook team `rpm: 2` → third request 429, whichever replica serves it.
  - Tiny budget exhausted across both replicas without overspend beyond the bound.
  - Trace rows in ClickHouse with tokens equal to the response `usage`.
  - Stopping `trace-worker` leaves requests unaffected.
- Live verification (scratch environment, as in M1/M2): control plane, two gateway replicas, mock providers, scripted checks for the done-when items. The ClickHouse part runs where ClickHouse is available (§6).
- Docs:
  - `02_IMPLEMENTATION_PLAN.md`: Phase 3 status row.
  - `01_ARCHITECTURE.md`:
    - §5.7 gets D4, D6, D8, D12 and D13.
    - §9 gets D14.
    - §6.1 gets the budget and price columns.
    - §6.3 gets the keyspace rows.
  - ADR-0005: "Budget reservations in Redis with per-field expiry".
  - README: limits, budgets, the 429 examples and the new CLI commands.

---

## 5. Files touched

| File | Change |
|---|---|
| `libs/tomato_common/.../projection.py` | `BudgetPolicy`, `TeamConfig.key_rpm` / `budget`, `RoutePolicy.max_output_tokens` |
| `libs/tomato_common/.../money.py` | cache-write price and cost |
| `libs/tomato_common/.../traces.py` | new: `TraceEvent` |
| `services/control_plane/migrations/versions/0003_*` | `budgets.strict`, cache-write price column |
| `services/control_plane/.../models.py`, `repositories.py`, `projection.py`, `services.py`, `cli.py` | project limits, CLI commands |
| `services/gateway/.../redis_scripts/preflight.lua`, `settle_budget.lua` | new |
| `services/gateway/.../limits.py` | new: `LimitsClient` |
| `services/gateway/.../accounting.py` | new: `UsageMeter` |
| `services/gateway/.../tracing.py` | new: event builder + emitter |
| `services/gateway/.../api.py`, `auth.py`, `errors.py`, `routing.py`, `schemas.py`, `streaming.py`, `settings.py`, `main.py`, `providers/anthropic.py` | wiring, headers, 429s, estimate, usage |
| `services/workers/` | new: trace worker |
| `infra/clickhouse/`, `infra/docker-compose*.yml`, `infra/seed/*.json`, `.github/workflows/ci.yml` | ClickHouse, worker, prices, CI |
| tests | per step above |

---

## 6. Risks and open points

| Risk / open point | Handling |
|---|---|
| **No ClickHouse and no Docker on this machine.** Step 6 cannot be verified locally the way the Redis parts can. | Resolved: WSL is not installed after all, so the real ClickHouse engine was run in-process with chDB (26.12, Windows build) in a throwaway environment, deleted afterwards. The HTTP client path is covered by CI's testcontainers. |
| The local fake Redis used for M2 runs may not support `HEXPIRE` inside Lua. | Check first. If it does not, those tests run only in CI on real Redis 8, and the live check uses a real Redis (WSL) instead. |
| GCRA and reservations use Redis time, which tests cannot fake. | Choose limits whose intervals are short (`rpm: 60` → 1 s); field expiry tested with a short TTL from settings. Month rollover uses the gateway clock, which time-machine controls. |
| The prompt estimate (~4 characters per token) can be low for Hindi or code, so strict mode can overshoot slightly. | Documented in D8; billing always uses provider usage, so only the reservation is affected. |
| `HVALS` over in-flight reservations is O(in-flight requests of one team). | Bounded by that team's concurrency; the architecture's "budget leasing" (§8) is the fix if a single team reaches thousands of concurrent requests. Measure before building it. |
| The total budget is not reconciled against ClickHouse yet (architecture §5.7 daily job). | Needs the scheduler worker; planned with the dashboard work in Phase 7. |
| The `gemini` question from M2 is still open. | Unchanged; must be settled before submission. |

---

## 7. Build result

All seven steps are built. `ruff format --check`, `ruff check` and `mypy --strict` are clean.

**Tests:** run with local Postgres + fake Redis through `TOMATO_TEST_DATABASE_URL` / `TOMATO_TEST_REDIS_URL`: 351 pass. The one failure is still the M1 pub/sub test (the fake Redis never delivers pub/sub messages; it needs a real Redis, as in CI). The 7 ClickHouse tests of the trace writer skip without Docker; they were run against the real ClickHouse engine (chDB 26.12, embedded) and all 16 worker tests passed. A mutation check confirmed the tests catch each of these being broken:

- Limits: a held request ignored, a refusal writing the rate-limit timestamp, an off-by-one burst, settle not freeing the reservation, an error path not closing the ledger.
- Traces: a refused request not traced, the fallback flag computed from the attempt count, an interrupted stream not flagged.
- Worker: acknowledging a failed batch, an off-by-one delivery limit, a missing deduplication window (either table), a ClickHouse outage not treated as one, an outage counted as a delivery, dead letters not acknowledged, rejected messages acknowledged silently, prompt and completion tokens swapped, a new group starting at new messages only.

**Live check** (control plane, two gateway replicas on one Redis, mock providers; 16/16, then the trace worker on the same Redis writing to ClickHouse):

- `rpm: 2` from the hook: the 1st and 2nd requests are served on different replicas and the 3rd is 429 `rate_limit_exceeded` with `Retry-After` and `X-RateLimit-*`.
- Usage equals the provider's, non-stream and stream (OpenAI SDK, both replicas), and through chaos fallback.
- `budget_inr: 0.002`, 20 concurrent requests across both replicas, then one at a time until refused: spend 2 184 µ₹ against a 2 000 µ₹ limit, within one request (273 µ₹) of it. The refusal names the limit (`₹0.002`), the month and the reset, with `Retry-After` until 1 January 2027 IST.
- All of it ran with the trace worker stopped: every request was served and its event waited in the stream.
- Then the worker drained the stream into ClickHouse in one insert. Every response's status, provider and tokens match its trace row; the budget team's spend in ClickHouse equals the spend Redis charged; the rollup equals the raw rows. A second run after a worker restart inserted only the new events, with no duplicates.

The live database was upgraded from `0002` to `0003`.

**Where the build differs from the plan:**

| Item | Change | Why |
|---|---|---|
| Tracing refused requests | The request ledger traces them in the endpoint, not in the exception handler. A request with an invalid key is not traced. | The endpoint knows the route, attempts and reservation; the handler does not. An invalid key has no team to file the trace under. |
| Trace id on errors | Every response, errors included, carries `X-Tomato-Trace-Id`. | Found in the live check: a refused caller could not quote its trace. |
| Redis timeout | `redis_timeout_s` setting (0.5 s) instead of a constant. | Tests against the local stand-in Redis need a longer one. |
| Duplicate inserts | Both ClickHouse tables keep a deduplication window, so a retried batch is dropped by the server and is not counted twice in the rollup. | `ReplacingMergeTree` alone fixes the raw rows but not the materialised rollup. |
| Worker failures | A ClickHouse outage is retried in place and never counts as a delivery. An undecodable message goes to the dead-letter stream at once. The 5-delivery rule covers everything else. | An outage must delay traces, not dead-letter them; a message that cannot be decoded will never succeed. |
| Rupee amounts in messages | Shown exactly, at least two decimals (`₹0.002`), never rounded to paise. | A budget below one paisa read as `₹0.00`. |
| Rollup columns | Client errors (4xx) and server errors (5xx) are counted separately. | A 429 and a provider outage mean different things on a dashboard. |

**Behaviour to know:** a reservation holds money until it is settled, so concurrent requests against a nearly spent soft budget can be refused while others are in flight (3 of 20 served in the burst above); sent one at a time, the rest of the budget is used. This is the price of never overspending beyond the documented bound.

**Update (2026-12-27):** all compose end-to-end suites passed on the server, 19 of 19 (`infra/e2e.sh`). **Still open:** Nothing has been verified with real provider keys. The `gemini` question from §6 is still open.
