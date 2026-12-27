# M2 — Routing and Resilience: Build Plan

The detailed build plan for Phase 2 of `02_IMPLEMENTATION_PLAN.md`. The design itself is in `01_ARCHITECTURE.md` §5.4 (routing policies) and §5.5 (resilience); this document turns it into concrete changes to the current code, in build order, with the tests that prove each step.

> **Brief:** per-route policy (cheapest, fastest, best quality). Automatic fallback on 429, 5xx and timeouts, with retries, backoff and a circuit breaker. With the chaos header on, requests must still succeed.

---

## 1. Goal and definition of done

**Goal:** a team's request succeeds whenever *any* allowed provider can serve it, and a sick provider stops receiving traffic quickly, without the gateway wasting time on it.

**Done when** (from Phase 2 of the implementation plan):

1. For every provider name P returned by `GET /api/eval/providers`, a request with `X-Tomato-Chaos: fail-provider=P` returns **200 from another provider**, for both stream and non-stream.
2. A provider returning 5xx or timeouts trips the circuit breaker, and the breaker state is **shared by two gateway replicas**. Half-open probes recover it.
3. Every case in §3.2 of the implementation plan has a passing test.
4. `ruff format --check`, `ruff check`, `mypy --strict` and the full test suite are green. Live verification against the mock provider with two gateway replicas passes (same approach as M1).

---

## 2. Starting point (what M1 already gives us)

| Already built | Where |
|---|---|
| `cheapest` and `best_quality` ranking, `tomato-cheap` / `tomato-best` aliases, `auto` → team strategy | `routing.py` |
| Capability filter (tools, vision, output-shaping fields) | `routing.py` |
| Error classification: 429 → `RATE_LIMITED`, 401/403 → `FATAL_PROVIDER`, 408/5xx/transport → `RETRYABLE`, else `FATAL_CLIENT`; `Retry-After` parsing | `providers/base.py` |
| Streaming commit point: nothing is sent before the provider's first chunk | `api.py` `_stream_completion`, `streaming.py` |
| Mid-stream failure → `stream_interrupted` error event + `[DONE]` | `streaming.py` `relay_events` |
| Client disconnect cancels the provider call | `streaming.py` |

| Missing (this plan) |
|---|
| Named per-route policies and the `X-Tomato-Route` header |
| `fastest` strategy (TTFT EWMA in Redis) and the `tomato-fast` alias |
| Attempt loop: retries with full-jitter backoff, cross-provider fallback (`api.py` still calls only `candidates[0]`) |
| TTFT, inter-chunk idle and total-deadline timeouts |
| 429 provider cooldown |
| Redis circuit breaker with half-open probes |
| Chaos header (flag-gated, never touches the breaker) |
| Mock provider with programmable failures |
| Per-request `attempts[]` record |

---

## 3. Design decisions

Decisions already fixed by the architecture are not repeated here; these are the ones the architecture leaves open, settled for implementation.

| # | Decision | Why |
|---|---|---|
| D1 | Route policies live in a new Postgres table and are projected into the existing `cfg:team:{t}` JSON (`TeamConfig.routes`). No new Redis key, no extra read on the hot path. | Team config is already in gateway memory; a route lookup is a dict access. |
| D2 | Every team always has a `default` route, created with the team. `X-Tomato-Route` absent → `default`. Unknown route name → **400 `invalid_request`** (`param: X-Tomato-Route`). | A typo silently falling back to `default` would hide a misconfiguration. Graders never send the header, so the contract is unaffected. |
| D3 | M2 implements the policy fields `strategy`, `candidates`, `strict_model`, `max_attempts`, `per_attempt_timeout_ms`, `ttft_timeout_ms`, `total_deadline_ms`. `cache`, `guardrails`, `shadow`, `max_output_tokens` arrive with M4, M5, G3 and M3. `weighted` arrives with the A/B bonus. | Each field ships with the phase that uses it; no unused config. |
| D4 | Defaults: `max_attempts = 4`, `per_attempt_timeout_ms = 60 000` (non-stream), `ttft_timeout_ms = 15 000`, idle 30 s, `total_deadline_ms = 120 000`. | Architecture §5.5 values; 4 attempts = one retry on the first choice + two fallbacks. |
| D5 | Timeouts use native mechanisms: httpx per-request `Timeout` (stream: `read = idle 30 s`; non-stream: `read = per-attempt timeout`), `asyncio.timeout()` for TTFT around the first chunk, and `asyncio.timeout_at()` for the whole-request deadline. | httpx's read timeout is exactly "no bytes for N seconds", which is the idle rule. No timer threads. |
| D6 | Candidate order for a known model id: requested deployment → same-tier deployments on other providers → other tiers. `strict_model: true` stops after the requested deployment (it can still be retried). `candidates` (allow-list) filters before ranking. | Matches §5.3 and §9 of the architecture; currently all tiers are mixed together. |
| D7 | `fastest` ranks by `stats:ttft:{deployment}` (EWMA, α = 0.2, TTL 1 h), updated only from **streamed** attempts (true time to first token). A deployment with no measurement gets a 1 000 ms prior so it is still explored. Ties: `fastest` → `cheapest` → `id`; `cheapest` → `fastest` → `id`; `best_quality` → `cheapest` → `id`. | Non-stream calls cannot observe first-token time; mixing total latency in would penalise long answers. The prior prevents a never-measured deployment from being starved. |
| D8 | Breaker clock is Redis `TIME` inside Lua, not the gateway clock. | One clock for all replicas; no skew between gateway hosts. |
| D9 | Breaker keys share the provider hash tag: `cb:{openai}`, `cb:{openai}:open`, `cb:{openai}:probe`; cooldown is `cooldown:{openai}`. | All of a provider's keys sit in one cluster slot, so the Lua script stays atomic when Redis is sharded. |
| D10 | Base open cooldown 30 s, doubled on each failed probe, cap 5 min. Probe slot TTL 10 s. | Architecture gives the cap and probe TTL; 30 s matches the failure window. |
| D11 | Breaker **reads** happen once per request in a single pipeline (`open` flags, `tripped` flags, cooldowns, TTFT values for all candidate providers). Breaker **writes** (outcomes, EWMA, cooldown) are fired as background tasks and never awaited on the request path. | Keeps the hot-path cost to one extra round trip (~1 ms). Phase 3 merges this pipeline with the revocation/RPM/budget preflight into one round trip. |
| D12 | If Redis is unreachable, breaker reads fail **open** (all providers treated as closed, no cooldowns, no EWMA) and log `breaker_state_unavailable`; writes are dropped and counted. | Same availability-first rule as the revocation check (§9 of the architecture). A Redis blip must not take routing down. |
| D13 | Chaos-failed providers are skipped **without a network call** and **do not consume `max_attempts`**. They never write breaker, cooldown or EWMA state. | A chaos test must exercise the real fallback path, and must not affect other tenants. |
| D14 | Final error when nothing succeeds: every attempt `FATAL_PROVIDER` → 502 `provider_error`; deadline hit → 504 `deadline_exceeded`; otherwise 503 `all_providers_unavailable` with `Retry-After: 1`. A `FATAL_CLIENT` error is returned at once as 400. | Error catalogue in architecture §5.17. |
| D15 | Context-length 400s (OpenAI `context_length_exceeded`, Anthropic "prompt is too long") are the one `FATAL_CLIENT` exception: retry on the next candidate with a **larger** `context_window`, else return 400. | Architecture §5.5; another provider fails the same way only if its window is no larger. |
| D16 | The mock provider is a **separate dev-only service** (`services/mock_provider`), speaking the OpenAI and Anthropic wire formats, with a control endpoint to program failures. It runs only under the compose `test` profile and is never in the production image. | It exercises the real adapters, httpx timeouts and the breaker end to end, which an in-process fake adapter would skip. |
| D17 | M2 builds `attempts[]` in memory and logs it in the `request_finished` line. It becomes part of the trace event when the trace pipeline lands (Phase 3 / M7). | No trace pipeline exists yet; the data shape is fixed now so M7 only adds the emitter. |
| D18 | Response headers: `X-Tomato-Provider` / `X-Tomato-Model` name the deployment that actually served; new `X-Tomato-Attempts: <n>` (network attempts made). | Makes fallback visible to callers and graders without reading logs. |

---

## 4. Build steps

Each step ends green (format, lint, types, tests) before the next starts.

### Step 1 — Route policies (config only)

- `tomato_common.projection`:
  - `RoutingStrategy` gains `FASTEST`.
  - New frozen model `RoutePolicy` with the D3 fields and D4 defaults; validators: `max_attempts ≥ 1`, all timeouts > 0, `ttft_timeout_ms ≤ total_deadline_ms`.
  - `TeamConfig.routes: dict[str, RoutePolicy]` (must contain `default`). `default_strategy` is replaced by the `default` route's strategy.
- Control plane:
  - Alembic migration: table `route_policies` (`team_id` FK, `name`, policy columns, `candidates text[]`), unique `(team_id, name)`, check constraints mirroring the validators.
  - `add_team` creates the `default` route in the same transaction (existing team flushes first, per the M1 FK fix). Existing teams are backfilled by the migration from `teams.default_strategy`, then that column is dropped.
  - Repository + service method to upsert/delete a route (re-projects the team config). CLI command `tomato-control set-route`; the HTTP admin endpoint comes with the admin API (G1).
- Gateway: `X-Tomato-Route` → `team.routes[...]` (D2). `tomato-fast` alias added to `MODEL_ALIASES` and `/v1/models`.

**Tests:** route projection round-trip; default route created with the team; unknown route → 400 `invalid_request` with `param`; `candidates` allow-list respected; constraint violations rejected by Postgres.

### Step 2 — Candidate selection and `fastest`

- `routing.py`: candidate order per D6; ranking with tie-breaks per D7; `fastest` reads EWMA values passed in (routing stays pure; no I/O in `routing.py`).
- `redis_scripts/record_ttft.lua`: atomic EWMA update + TTL.

**Tests:** cheapest picks lowest estimated cost; fastest follows EWMA changes (lower value wins after updates); unmeasured deployment uses the prior; best_quality follows scores; ties are deterministic; `strict_model` produces a single candidate; same-tier before cross-tier; tool requests never routed to non-tool deployments (existing). EWMA Lua tested against real Redis (testcontainers).

### Step 3 — Circuit breaker

- `breaker.py`: `CircuitBreakerClient` (wraps the Redis client and the loaded script).
  - `read_states(providers) -> dict[str, ProviderHealth]` — one pipeline (D11): `EXISTS cb:{p}:open`, `HGET cb:{p} tripped`, `PTTL cooldown:{p}`, `MGET stats:ttft:*`. `ProviderHealth` is `closed | open | half_open | cooling_down`.
  - `try_acquire_probe(provider, trace_id)` — `SET cb:{p}:probe <trace_id> NX PX 10000`.
  - `record(provider, outcome, *, probe_id)` — calls the Lua script; background task (D11).
  - `cool_down(provider, retry_after_s)` — `SET cooldown:{p} 1 PX <ms>` (Retry-After default 1 s, capped at 60 s).
- `redis_scripts/record_breaker_outcome.lua`, O(window) per call, no Python timers:
  - Per-second buckets `ok:<sec>` / `fail:<sec>` in hash `cb:{p}`, each field expiring with `HEXPIRE 31`; `consecutive_failures` field.
  - **Closed:** open when (`fail/(ok+fail) ≥ 0.5` and `ok+fail ≥ 10` over 30 s) or `consecutive_failures ≥ 5` → `SET cb:{p}:open 1 PX <cooldown>`, `HSET tripped 1 cooldown_ms <cooldown>`.
  - **Half-open** (`tripped` set, `open` key absent — the TTL expiring *is* the transition): probe success increments `probe_successes`; at 3 → clear `tripped`, reset window and cooldown. Probe failure → reopen with `min(cooldown × 2, 300 000)`.
  - Releases the probe slot only if it still holds this request's `trace_id`.
- What counts (architecture §5.5): `RETRYABLE` and `FATAL_PROVIDER` failures (including TTFT timeout and mid-stream failure) count; 429, `FATAL_CLIENT`, chaos and client disconnect do not.

**Tests (real Redis):** opens on the rate rule; does not open below 10 calls; opens on 5 consecutive failures; open provider reported `open`; `open` key expiry → `half_open` (tests shrink cooldown via settings and expire keys with `PEXPIRE`, since Redis time cannot be faked); only one concurrent probe wins; 3 probe successes close; probe failure doubles cooldown up to the cap; 429 sets cooldown only; state seen identically by two gateway app instances on the same Redis; Redis down → reads fail open, request still served.

### Step 4 — Attempt loop, backoff, timeouts

- `attempts.py`:
  - `full_jitter_backoff(attempt, rng) -> seconds` = `rng.uniform(0, min(2.0, 0.1 × 2^attempt))`, clipped to the remaining deadline. RNG is injected (seeded in tests).
  - `AttemptRecord` (frozen dataclass): `deployment`, `provider`, `outcome` (`success | failed | chaos_failed | skipped_open | skipped_cooldown | skipped_probe`), `error_class`, `status_code`, `latency_ms`, `ttft_ms`.
  - `AttemptRunner.run(candidates, policy, request, chaos)`: the loop below, wrapped in `asyncio.timeout_at(deadline)`.
- Loop rules, per candidate in order:
  1. Chaos-failed provider → record `chaos_failed`, next (D13).
  2. Cooling down → `skipped_cooldown`, next. Open → moved to the end of the list (tried only if everything else failed). Half-open → try the probe slot; lost → `skipped_probe`, next.
  3. Attempt (non-stream: `complete`; stream: open the stream and wait for the first chunk under the TTFT timeout). Success → record success + TTFT, return.
  4. Failure by class:
     - `RETRYABLE` → if this deployment has not been retried yet: backoff, retry once; else next candidate.
     - `RATE_LIMITED` → `cool_down`, next candidate immediately (no retry, no breaker).
     - `FATAL_PROVIDER` → log `provider_auth_failed` (alert signal), next candidate.
     - `FATAL_CLIENT` → raise 400 now (context-length exception per D15).
  5. Stop when `max_attempts` network attempts are used or the deadline is hit.
- Streaming: `_stream_completion` hands the runner a "start stream + wait for first chunk" attempt, so fallback happens strictly **before** the commit point. After commit, `relay_events` reports the mid-stream outcome to the breaker through a callback; no fallback (no duplicate content).
- `ProviderAdapter.complete/stream` take an `httpx.Timeout` per call (D5); `ProviderRegistry` clients keep only the connect (2 s) and pool (1 s) limits as defaults.
- `errors.py`: `DeadlineExceededError` (504 `deadline_exceeded`); final-error mapping per D14.
- `api.py`: replaces `candidates[0]` with the runner; sets `X-Tomato-Attempts` (D18); logs `attempts` in `request_finished` (D17).

**Tests (respx, seeded RNG):** 503 then 200 on the same provider → one retry, no fallback; 503 twice → fallback to the next provider; 429 with `Retry-After` → immediate fallback, cooldown key set with that TTL, breaker untouched; TTFT timeout → fallback; total deadline never exceeded across retries + backoff (asserted against the clock), 504 when hit; 400 → returned, no fallback, breaker untouched; 401 from provider → fallback; context-length 400 → larger-window candidate; failure after the first chunk → error event + `[DONE]`, no content from a second provider; backoff values bounded by cap and deadline; disconnect during backoff cancels the loop.

### Step 5 — Chaos header

- `GatewaySettings.test_hooks_enabled` (`TOMATO_TEST_HOOKS_ENABLED`, default `false`), same flag the control plane uses.
- `chaos.py`: `parse_chaos(header, enabled) -> frozenset[str]` — `fail-provider=a,b`, case-insensitive, whitespace-tolerant; flag off → empty set; malformed → empty set + `chaos_header_ignored` log (never an error for normal traffic).
- Passed into the runner (step 4, rule 1).

**Tests:** chaos on each provider → 200 from another, stream and non-stream, `attempts[]` shows `chaos_failed` and the serving provider; chaos on all → 503 `all_providers_unavailable`; breaker, cooldown and EWMA keys unchanged after chaos (assert Redis contents); header ignored when the flag is off; unknown provider name ignored.

### Step 6 — Mock provider and end-to-end check

- `services/mock_provider` (Starlette, dev-only, D16): `/<provider>/v1/chat/completions` (OpenAI wire) and `/<provider>/v1/messages` (Anthropic wire), stream and non-stream, tool calls; `POST /_program` with `{provider, mode, value, times}` where `mode ∈ ok | status | rate_limited | hang | slow_first_chunk | die_mid_stream` (`times` omitted = lasting default); `GET /_calls` for assertions; `DELETE /_program` resets.
- Compose test overlay `infra/docker-compose.test.yml`: mock provider + `infra/seed/catalog.mock.json` pointing all providers at it, test hooks on, short breaker cooldown; gateway ×2 behind Caddy (already present).
- `tests/e2e/test_resilience.py`: the done-when items run through Caddy against both replicas — chaos per provider (from `/api/eval/providers`), breaker trips on replica A and is honoured by replica B, half-open probe recovers.

**Live verification:** same as M1, using the scratch environment until Docker is available: run both gateway replicas on different ports against one Redis and the mock provider, and run the scripted checks.

### Step 7 — Docs

- `02_IMPLEMENTATION_PLAN.md` status row for Phase 2.
- `01_ARCHITECTURE.md`: decisions D2, D7, D11–D14, D18 folded into §5.4/§5.5/§5.17; keyspace table updated with hash-tagged breaker keys.
- ADR-0004: "Circuit breaker in Redis Lua, shared by all gateway replicas".
- README: route policy example and chaos header usage.

---

## 5. Files touched

| File | Change |
|---|---|
| `libs/tomato_common/.../projection.py` | `RoutePolicy`, `FASTEST`, `TeamConfig.routes` |
| `services/control_plane/migrations/versions/*` | `route_policies` table, backfill, drop `default_strategy` |
| `services/control_plane/.../models.py`, `repositories.py`, `services.py`, `projection.py`, `cli.py` | route model, upsert, projection, `set-route` |
| `services/gateway/.../routing.py` | D6 order, `fastest`, tie-breaks, allow-list |
| `services/gateway/.../breaker.py` | new: `CircuitBreakerClient` |
| `services/gateway/.../attempts.py` | new: runner, backoff, `AttemptRecord` |
| `services/gateway/.../chaos.py` | new: header parser |
| `services/gateway/.../redis_scripts/record_breaker_outcome.lua`, `record_ttft.lua` | new |
| `services/gateway/.../providers/base.py`, `registry.py` | per-call timeouts |
| `services/gateway/.../streaming.py` | mid-stream outcome callback |
| `services/gateway/.../api.py`, `errors.py`, `settings.py`, `main.py` | runner wiring, 504, flag, script loading |
| `services/mock_provider/` | new dev-only service |
| `infra/docker-compose.yml` | `test` profile |
| tests | per step above |

---

## 6. Risks and open points

| Risk / open point | Handling |
|---|---|
| **Chaos on two providers while the third has no key.** `/api/eval/providers` lists `gemini`, but the gateway has no Gemini key. `fail-provider=openai,anthropic` would leave nothing servable → 503. | Kept open by decision. Options: list only providers with credentials, or add a Gemini key. Must be settled before submission. |
| Redis `TIME` can't be faked in tests. | Shrink windows/cooldowns via settings; move time with `PEXPIRE`; Python-side logic uses an injected clock. |
| Background breaker writes can be lost on a crash. | Acceptable: losing one outcome only delays a trip by one call. Counted in a metric. |
| Open providers are tried last, so an all-open outage still costs one attempt per provider. | Bounded by `max_attempts` and the deadline; matches architecture §5.4. |
| `fastest` has no signal for non-stream-only traffic. | Prior + stream measurements (D7); revisit with real traffic data (do not optimise blindly). |
| Docker is still not installed, so testcontainers suites skip locally. | CI runs them; live scratch verification covers the gap locally, as in M1. |

---

## 7. Build result

All seven steps are built. `ruff format --check`, `ruff check` and `mypy --strict` are clean.

**Tests:** run with local Postgres + fake Redis through `TOMATO_TEST_DATABASE_URL` / `TOMATO_TEST_REDIS_URL`: 232 pass. The one failure is the M1 pub/sub test: the fake Redis server accepts subscriptions but never delivers messages. It needs a real Redis (CI). Without those variables, the Docker-only suites skip as before. A mutation check confirmed the tests catch each of these being broken: the chaos skip, the one same-model retry, the consecutive-failure rule, and open-breaker providers going last.

**Live check** (control plane, two gateway replicas on one Redis, mock providers; 27/27):

- Chaos on every provider through the OpenAI SDK, stream and non-stream, on both replicas.
- Chaos on all providers gives 503.
- One 503 gives a retry on the same model, with no fallback.
- A 429 makes the gateway fall back at once, and the cooldown is honoured by the other replica.
- A 400 is passed through to the caller.
- A failure after the first chunk ends the stream with an error event and `[DONE]`, with no content from a second provider.
- The breaker opened on replica A is honoured by replica B; half-open probes close it.
- `tomato-fast` follows measured TTFT, even when it disagrees with cheapest.
- An unknown route gives 400; a route set with `tomato-control set-route` is applied.
- A hung provider makes the gateway fall back after the TTFT timeout.

The migration was applied to the existing M1 database: each of 17 teams got its `default` route.

**Where the build differs from the plan:**

| Item | Change | Why |
|---|---|---|
| Timeouts | A timed-out attempt is not retried on the same deployment; the next candidate is tried. | A hung provider already used its whole budget; retrying it doubles the wait for nothing. |
| Deadline | The total deadline covers attempts up to the commit point. A stream that is already flowing is bounded by the idle timeout, not cut at the deadline. | Cutting a healthy answer half-way helps nobody. |
| Breaker window | Old buckets are dropped by the Lua script itself, not with per-field `HEXPIRE`. | Same O(window) bound, fewer moving parts, and it runs on any Redis. |
| Mock provider flag | No `TOMATO_MOCK_PROVIDER_ENABLED`. The mock is its own service and image, used only by the test overlay. | Code that must never run in production is safer outside the production image than behind a flag. `03` and `04` were updated. |
| M1 test fixes found on the first local run of the integration suites | Test prices too small to differ after rounding; pub/sub test race (now republishes); app startup in tests cached production logging and hid logs from later tests (root `conftest.py` keeps default logging). | These suites had never run before: no Docker. |

**Update (2026-12-27):** all compose end-to-end suites passed on the server, 19 of 19 (`infra/e2e.sh`). **Still open:** Nothing has been verified with real provider keys. The `gemini` question from §6 is still open.
