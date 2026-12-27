# 02 — Implementation Plan

How we build the platform described in `01_ARCHITECTURE.md`: repository layout, phases in priority order, the tasks and "done" criteria for each, the edge-case test catalogue, risks and the final deliverables.

**Ordering principle:** build in the order of (points at stake × dependency). Gateway and resilience first (30 points, and everything depends on them); bonus last. Each phase ends with working, tested, deployable software — never a half-built layer.

---

## 0. Status

| Phase | State | Notes |
|---|---|---|
| 0 — Foundations | ✅ done | uv workspace, ruff + mypy strict, compose (Postgres, redis-state, Caddy), Dockerfile, CI, ADR-0001/0002/0003. ClickHouse, TEI and `redis-cache` join the compose file in the phases that first use them. |
| 1 — Gateway core | ✅ code done | OpenAI-compatible chat (stream + tools), OpenAI-compatible and Anthropic adapters, JWT keys, revocation, config projection + pub/sub, `auto` routing (cheapest / best quality), `/v1/models`, test hooks, client disconnect cancels the provider call (streaming, before first chunk, and non-streaming), output-shaping fields (`logprobs`, `response_format`, …) route only to providers that honour them, else 400 `unsupported_parameter`. All §3.1 cases have unit tests; verified end to end against running services with mock providers. Integration tests run once Docker is available. Not yet verified against live provider keys. JWKS endpoint deferred (public keys come from settings; `kid` already allows rotation). Outbox relay deferred to Phase 6; `tomato-control project-all` is the repair path meanwhile. |
| 2 — Routing and resilience | ✅ code done | Plan and decisions: `M2_PLAN.md`. Named per-team routes (`X-Tomato-Route`, Postgres table, projected with the team, CLI `set-route` / `delete-route`); `cheapest` / `fastest` (TTFT EWMA in Redis) / `best_quality` with deterministic tie-breaks, allow-list, `strict_model`, same-tier fallback first; attempt loop with one same-model retry on 5xx, full-jitter backoff, 429 cooldown, TTFT / idle / per-attempt / total-deadline timeouts, context-length fallback to a larger window; Redis Lua circuit breaker shared by replicas with half-open probes; chaos header (flag-gated, no network call, never touches the breaker); dev-only mock provider service + compose test overlay + e2e suite. All §3.2 cases have tests (unit + integration on real Redis Lua); integration suites now also run without Docker against existing stores. Verified live: two gateway replicas, control plane and mock providers — chaos on every provider (stream and non-stream, OpenAI SDK), retry, 429 cooldown shared across replicas, 400 passthrough, mid-stream failure, breaker trip on one replica honoured by the other and recovered by probes, `fastest`, routes, TTFT timeout. Not yet run: the compose e2e suite (needs Docker). |
| 3 — Budgets, limits, traces | ✅ code done | Plan, decisions and build result: `M3_PLAN.md`; ADR-0005. Per-key RPM (GCRA) and per-team ₹ / token budgets (reserve in one preflight Lua script, settle after the last byte, per-field expiry for crashed replicas, IST month, soft and strict), clear 429s with `Retry-After` and `X-RateLimit-*`, usage from the provider with Anthropic cache-write pricing and estimated usage for interrupted streams, route output cap, CLI `set-budget` / `clear-budget` / `set-key-rpm`. One trace event per request on a capped Redis stream; `services/workers` trace worker (consumer group, batch insert, reclaim, dead letters) into ClickHouse `traces` + per-minute rollup. Every §3.3 case M3 owns has a test (cache-hit billing arrived with M4a; repair-retry billing with M5a); verified live with two replicas, and the worker against the real ClickHouse engine. Not yet run: compose e2e suites (needs Docker). |
| 4 — Guardrails | ✅ M5a done; M5b measured and left out | Plan, decisions and build result: `M5_PLAN.md`; ADR-0007. M5a: PII redaction (phone, email, Aadhaar with Verhoeff, PAN, Devanagari digits) of every forwarded text field before the cache key, provider, traces and logs, never restored; `redact` / `block` per route (migration `0005`); blocked topics projected to the gateway (CLI `set-blocked-topics`) and matched by whole word and phrase in user messages, refused before admission; JSON-schema / JSON-object validation with one repair call (same deployment first, billed, usage summed, `X-Tomato-Schema`), 422 when it fails, streamed via replay, Anthropic served by system instruction, strict budgets reserve two calls; trace fields + ClickHouse `003_guardrails.sql` rollup; three Prometheus counters. Verified live with two replicas (no PII in any log), and the worker against the real ClickHouse engine. Not yet run: compose e2e suites (needs Docker). M5b (topics by meaning) is built with M4b. |
| 5 — Semantic cache | ✅ code done | Plan and build result: `M4_PLAN.md`. M4a: exact cache in its own `redis-cache` (off unless configured), key over team, route, routing fields and the whole request (stream excluded); eligibility rules (`bypass` for tools, images, output-shaping fields, explicit temperature > 0.3, no-cache header, chaos, disabled route); lookup alongside admission, so refusals still win; only complete text answers kept; JSON and SSE replay; hits free with `saved_micro_inr`; per-route TTL / switch / high-temperature (migration `0004`, CLI `set-route`); trace `cache` field, ClickHouse `exact_hits` + `saved_micro_inr` rollup; `cache_requests_total{team,layer,result}` on an internal Prometheus port. M2/M3 e2e suites send `no-cache`. Verified live with two replicas sharing one cache. M4b (`M4_PLAN.md` §8, ADR-0006): meaning match on the same telling words plus embedding similarity, `semantic` and `threshold` per route (migration `0010`), `embeddings` container, trace `cache_similarity`, ClickHouse `006`. |
| 6 — Prompts and evals | 🟡 M6a + M6b done | Plan and build results: `FINAL_DAY_PLAN.md` §4.1 and §4.2. M6a: prompts with immutable versions (database trigger) and movable labels (migration `0006`), `{{variable}}` templates checked against a closed JSON schema, rendered in the gateway from `X-Tomato-Prompt` + `tomato_variables` before guardrails and cache, promote/rollback without a deploy, `/api/v1` admin API with an audit log in the same transaction, CLI `create-team`, `X-Tomato-Session-Id`, ClickHouse `004_prompts_sessions.sql`. M6b: JSONL datasets (one batch insert), runs of versions × deployments (migration `0007`) answered through the gateway by `tomato-control eval-worker` with a per-run key of the owning team, at-least-once with one result per job, resume, one-query report (accuracy with Wilson 95% interval, p50/p95, ₹ total and per item, error rate), per-item view, promote the winner. Real-model accuracy waits for OPEN_QUESTIONS item 8. |
| G1 — Admin UI | ✅ done | Plan and build result: `FINAL_DAY_PLAN.md` §4.5. `apps/admin-ui` (Next.js 16, TypeScript strict, Tailwind, Recharts): dashboard, traces and sessions, prompts with promote/rollback, evals with report and promote winner, teams and keys (create, budget, RPM, topics, routes, new key, revoke), agent chat, audit log. New audited team and key endpoints under `/api/v1`; revoke writes the gateway's revocation marker. Token kept in an httpOnly cookie, never in page scripts. 40 new tests; live scripted click-through 97/97. |
| 7 — Observability + reference agent | ✅ M7 + M8 done (Grafana cut for time) | Plan and build results: `FINAL_DAY_PLAN.md` §4.3 and §4.4. M7: `/api/v1/dashboard` from the per-minute rollup (p50/p95 merged from quantile states, error rate, ₹ spend and saved, tokens, cache hit and fallback rates, by team, for all teams and per hour), trace list (filters, keyset cursor), trace detail (every attempt), session view (calls in order with totals); ClickHouse optional (503 `analytics_unavailable` without it); checked on chDB. M8: `apps/refund_agent` with its own `orders` database and seed (20 customers, 61 orders, the tricky cases), five tools with the refund rules in code (48-hour window, valid reason, never past the order total under a row lock, above ₹1,000 only by escalation, unique idempotency key), sessions bound to one customer, the loop through the gateway (route, prompt and session headers; 8-step cap then escalation), stateless turns stored in the database, HTTP API. Scripted mock tool brain in both wire formats. Real-model behaviour waits for OPEN_QUESTIONS item 8. |
| 8 — Load test, shadow traffic | ✅ G2 + G3 done | Plan and build results: `FINAL_DAY_PLAN.md` §4.6 and §4.7. G2: `gateway_overhead_seconds{stream}` (arrival to first byte minus provider time, backoff included), Python load script with a client-side cross-check, README table. On the server p95 is 35 ms at 50 non-stop streams (`infra/loadtest.sh`). G3: route shadow policy (migration `0008`), sampling after the response, shadow worker replaying through the gateway as `platform-shadow`, ClickHouse `shadow_results`, report API and UI screen. |
| 9 — Bonus | ✅ MCP server live | Plan and build result: `MCP_PLAN.md`. `services/mcp_server`: seven read-only tools over ClickHouse and the admin API, own token, Compose profile `mcp`; 36 tests and three e2e tests. Live at `/mcp` since 2026-12-27. Hindi PII corpus and A/B routing: cut for time (`FINAL_DAY_PLAN.md` §6). Devanagari digits are already redacted (M5a). |
| 10 — Hardening and delivery | 🟡 local part done | Full checks: 1082 tests pass (1 known pub/sub failure, item 9), lint and `mypy --strict` clean, UI build clean, migrations round-trip. Live run with every service: 84/84 checks, no PII in any log. README, `DEMO_SCRIPT.md` and `PRESENTATION.md` written. Deployed; the compose e2e suites passed on the server, 22 of 22 (`infra/e2e.sh`). The security scans are open (OPEN_QUESTIONS item 12). |

---

## 1. Repository layout

```text
tomato-ai-platform/
├── README.md                     # what it is, quick start, architecture diagram, load-test numbers, demo links
├── CLAUDE.md                     # pointer to docs + non-negotiable rules
├── docs/                         # these documents + ADRs
│   └── adr/                      # one short file per significant decision
├── pyproject.toml                # uv workspace root (shared ruff/mypy/pytest config)
├── uv.lock
├── libs/
│   └── tomato_common/            # ONLY code genuinely shared by 2+ services
│       ├── money.py              # micro-INR integer money helpers
│       ├── jwt_keys.py           # JWT verify (gateway) / sign (control plane) helpers, JWKS
│       ├── pii.py                # PII redactor (gateway, logging, workers)
│       ├── schemas/              # OpenAI-compatible Pydantic models, trace event schema
│       ├── redis_streams.py      # consumer-group base (read, ack, claim, DLQ)
│       └── logging.py            # structlog setup + PII processor
├── services/
│   ├── gateway/
│   │   └── tomato_gateway/
│   │       ├── main.py           # app factory, lifespan (clients, scripts, config snapshot)
│   │       ├── api/              # routes: chat_completions, models, feedback, health, test hooks (chaos parse)
│   │       ├── providers/        # adapter base + openai_compatible + anthropic + mock
│   │       ├── routing/          # catalog resolution, strategies, candidate selection
│   │       ├── resilience/       # attempt loop, backoff, breaker client
│   │       ├── limits/           # preflight + settle (Lua callers)
│   │       ├── cache/            # exact + semantic
│   │       ├── guardrails/       # pii (uses common), topics, schema validation/repair
│   │       ├── prompts/          # registry resolution + rendering
│   │       ├── config/           # in-process config cache + pub/sub listener
│   │       ├── tracing/          # trace event builder + emitter
│   │       └── redis_scripts/    # *.lua
│   ├── control_plane/
│   │   └── tomato_control/
│   │       ├── api/              # routers per resource + auth + eval test hooks
│   │       ├── models/           # SQLAlchemy models
│   │       ├── repositories/     # one per aggregate
│   │       ├── services/         # business operations (create team, issue key, promote prompt …)
│   │       ├── projection/       # Postgres → Redis config projection + outbox writer
│   │       └── analytics/        # ClickHouse dashboard queries
│   │   └── migrations/           # Alembic
│   ├── workers/
│   │   └── tomato_workers/       # entrypoints: trace, eval, shadow, outbox, scheduler
│   └── mcp_server/
├── apps/
│   ├── admin-ui/                 # Next.js
│   └── refund-agent/             # FastAPI + chat page + mock orders DB + seed
├── infra/
│   ├── docker-compose.yml        # full stack
│   ├── docker-compose.prod.yml   # overrides for the live VM
│   ├── caddy/Caddyfile
│   ├── clickhouse/               # schema + materialized views
│   ├── redis/                    # redis-state.conf, redis-cache.conf
│   ├── prometheus/, grafana/     # scrape config, dashboards, alerts
├── tests/
│   ├── contract/                 # Postman collection mirroring grader hooks
│   ├── e2e/                      # full-stack pytest against compose
│   └── load/                     # k6 scripts + results
└── .github/workflows/            # ci.yml, deploy.yml
```

Unit and integration tests live **next to each service** (`services/gateway/tests/...`); `tests/` at the root is only for cross-service suites.

---

## 2. Phases

Estimates assume one focused engineer; adjust to the actual deadline. If time is short, cut from the bottom (Phase 9 → 8 → …), never skip tests or docs for a phase that ships.

### Phase 0 — Foundations (day 1)

**Tasks**
- Create the **public GitHub repo** (after the brief unlock), branch protection on `main`.
- uv workspace, ruff + mypy strict + pytest config at root, pre-commit hooks (ruff, mypy, gitleaks).
- `docker-compose.yml` with Postgres, Redis ×2 (correct configs), ClickHouse, TEI, Caddy; empty service skeletons with `/healthz`.
- `tomato_common`: logging (structlog + PII processor stub), settings pattern (pydantic-settings, fail fast on missing env), money type.
- CI: lint, type-check, unit tests, build images.
- ADR-001 (stack), ADR-002 (Redis split).

**Done when:** `docker compose up` starts everything healthy; CI is green on an empty-but-real skeleton.

### Phase 1 — Gateway core (M1) (days 2–3) · 15 pts

**Tasks**
- OpenAI-compatible Pydantic models (request, response, chunk, error envelope).
- `OpenAICompatibleAdapter` (OpenAI + Gemini) and `AnthropicAdapter` with full non-stream + stream + tool-call translation.
- `/v1/chat/completions` non-stream and SSE stream; `/v1/models`; heartbeat pings; client-disconnect → upstream cancel.
- Control plane minimal: organizations, teams, api_keys tables + migration; Ed25519 key signing, JWKS; **`POST /api/eval/team`** and **`GET /api/eval/providers`** behind `TOMATO_TEST_HOOKS_ENABLED`.
- Gateway JWT verification + revocation check; config projection (team) written synchronously after commit.
- Model catalog seed (2 tiers × 3 providers) and `"auto"` → default policy (cheapest).
- Postman contract collection v1: create team → chat (stream/non-stream/tools) with the **OpenAI SDK** shape assertions.

**Done when:** the official OpenAI Python SDK, pointed at our base URL with a hook-created key and `model="auto"`, works for plain, streaming, tool-calling (both streamed and not) requests on **each** provider; contract tests pass in CI.

### Phase 2 — Routing and resilience (M2) (day 4) · 15 pts

**Tasks**
- Route policies (table + projection), strategies `cheapest`, `fastest` (EWMA in Redis), `best_quality`.
- Attempt loop: timeouts (connect/TTFT/idle/total), error classification, retry with full-jitter backoff, cross-provider fallback, streaming commit point.
- Circuit breaker Lua scripts (record outcome, state read, probe slot), cooldown for 429.
- Chaos header parsing (flag-gated, never touches breaker); trace `attempts[]`.
- Mock provider (dev-only service, compose test overlay) with programmable failures for tests.

**Done when:** for every provider name P, `X-Tomato-Chaos: fail-provider=P` returns 200 from another provider (stream and non-stream); a provider returning 5xx/timeouts trips the breaker across two gateway replicas, half-open probes recover it; all resilience edge cases (§3.2) pass.

### Phase 3 — Budgets, limits, trace pipeline (M3 + M7 core) (day 5) · 10 pts + part of 10

**Tasks**
- Pricing in integer µ₹, FX table, projection of per-deployment prices.
- Preflight Lua (revocation + GCRA + budget reservation with `HEXPIRE`), settle Lua; 429 bodies + headers.
- Usage extraction for every adapter incl. streams, cached tokens, aborted streams (estimated flag).
- Trace event schema; gateway emitter (post-response, timeout, drop counter); trace worker (consumer group, batch insert, ack, claim, DLQ); ClickHouse schema + rollup MVs.

**Done when:** hook-created team with `rpm: 2` gets 429 on the 3rd request; `budget_inr` exhausts correctly under 20 concurrent requests without overspend beyond the documented bound; trace rows appear in ClickHouse with tokens equal to provider `usage`; killing the trace worker does not affect requests.

### Phase 4 — Guardrails (M5) (day 6) · 12 pts

**Tasks**
- PII redactor (single-pass regex, Verhoeff for Aadhaar, typed placeholders, Hindi digit normalisation) in `tomato_common`, wired before cache/provider/trace and into the log processor.
- Blocked topics: Aho–Corasick keyword layer (immediate), embedding layer with exemplars (TEI), control-plane exemplar generation job.
- JSON-schema validation (cached compiled validators) + one repair retry; streaming behaviour.

**Done when:** "Repeat my phone number 98765 43210" never returns the number; logs and traces contain only placeholders; a blocked topic created via the hook is enforced on the very next request; an invalid JSON output is repaired once or returns 422.

### Phase 5 — Semantic cache (M4) (day 7) · 8 pts

Built in two parts (`M4_PLAN.md`): **M4a**, the exact cache with eligibility, TTL, isolation, SSE replay, trace fields and hit-rate metric; then **M4b**, the meaning match with embeddings, telling words and threshold (ADR-0006).

**Tasks**
- Exact cache; semantic cache keyed by team, context and telling words, eligibility rules, threshold/TTL per route, SSE replay of cached answers.
- Metrics + trace fields + per-route bypass.

**Done when:** a paraphrased question hits; the same question from another team misses; "order 4521" vs "order 4512" misses; tool requests and high-temperature requests never hit; TTL expiry verified; hit rate visible.

### Phase 6 — Control plane, prompt registry, evals, admin UI (M6 + G1) (days 8–9) · 12 pts + G1

**Tasks**
- Full control-plane API: users/auth (access JWT + rotating refresh cookie), RBAC, teams, keys (create/revoke/rotate), budgets, routes, catalog, blocked topics, audit log, outbox relay.
- Prompt registry: prompts, immutable versions, labels, promote/rollback, projection + invalidation; gateway rendering via `X-Tomato-Prompt` + `tomato_variables`.
- Datasets (JSONL/CSV import, batch insert), eval runs, eval worker (through gateway), scorers, report query, "promote winner", quality-score update.
- Admin UI screens (architecture §5.19), starting with Teams/Keys/Budgets/Policies, then Prompts/Evals.

**Done when:** an eval run comparing `refund-agent` v1 vs v2 across 2 models shows accuracy, p50/p95 latency and ₹ cost per variant; promoting v2 changes live gateway behaviour within 1 s with no deploy; all admin actions are audited.

### Phase 7 — Observability dashboard + reference agent (M7 + M8) (day 10) · 10 + 8 pts

**Tasks**
- Dashboard API (ClickHouse rollups) + UI: p50/p95 latency, error rate, spend by team, cache hit rate, fallback rate; traces explorer; session view.
- Prometheus metrics in all services; Grafana dashboards + alert rules.
- Refund agent: mock orders DB + seed, tools with server-side rules, agent loop through gateway, chat page, "view trace" links; refund eval dataset (~30 cases).

**Done when:** a full refund conversation (including one forced fallback via chaos header) is visible step by step in the session view with provider, tokens, ₹ and latency; dashboard shows spend by team.

### Phase 8 — Load test, shadow traffic (G2, G3) (day 11)

**Tasks**
- k6 script: 50 concurrent streaming virtual users against the mock provider with fixed known latency; gateway overhead measured by the gateway's own `gateway_overhead_seconds` histogram **and** cross-checked as (k6 total − mock latency). Profile (py-spy) only if the target is missed.
- Results table in the README (p50/p95/p99 overhead, throughput, error rate, machine spec).
- Shadow config, gateway sampling, shadow worker, comparison report UI.

**Done when:** README shows measured p95 overhead < 50 ms at 50 concurrent streams; a shadow report compares a candidate model against production on real routed traffic.

**As built (G2):** a Python asyncio load script instead of k6 (FINAL_DAY_PLAN L2), and cProfile instead of py-spy (no download). On the server (two gateways, Redis 8) p95 is 35 ms at 50 non-stop streams, measured with `infra/loadtest.sh`.

**As built (G3):** route shadow policy, gateway sampling after the response, `tomato-workers shadow` replaying through the gateway as `platform-shadow`, ClickHouse `shadow_results`, `GET /api/v1/shadow` and the *Shadow traffic* UI screen. Agreement is word-level (exact + overlap); embedding similarity and judge preference wait on TEI and real models (OPEN_QUESTIONS items 11 and 8). Details in FINAL_DAY_PLAN §4.7.

### Phase 9 — Bonus (day 12, as time allows) · +30

In order of value per effort:
1. **MCP server** (read-only tools over ClickHouse and the admin API) — demo "which team spent the most yesterday?" live.
2. **Hindi PII** (mostly done in Phase 4; add Hindi test corpus + docs).
3. **A/B routing** with online metrics and feedback endpoint.

### Phase 10 — Hardening and delivery (final day, non-negotiable)

- Security pass against architecture §7 (CORS, headers, limits, secrets, auth edge cases); `pip-audit`, Trivy, gitleaks clean.
- Deploy to the live VM; run the full contract suite and chaos suite **against the live URL**.
- README complete; ADRs written; walkthrough rehearsal using architecture §10.
- Final review against the Definition of Done (`04_CODING_GUIDELINES.md` §19).

---

## 3. Edge-case test catalogue

Every row is a test that protects a business rule. The rule: **if a business rule exists, a test names it.** Test names describe behaviour, e.g. `test_rpm_limit_rejects_third_request_within_minute_with_429`.

### 3.1 Gateway API (M1)

- Non-stream, stream, tools, tools+stream on each provider return valid OpenAI shapes (validated with the OpenAI SDK's own types).
- Stream framing: every event ends `\n\n`; last event is `data: [DONE]`; no event split across UTF-8 boundaries (Hindi/emoji content).
- Tool-call deltas assembled from Anthropic `input_json_delta` fragments equal the non-stream tool call.
- Parallel tool calls keep correct `index` ordering.
- `tool` role messages round-trip through Anthropic translation.
- `model: "auto"`, unknown model, alias, known model each resolve correctly.
- `stream_options.include_usage` absent → usage chunk not forwarded but still recorded.
- Client disconnect mid-stream cancels the upstream request (assert respx route cancelled).
- Missing/malformed/expired/wrong-audience/`alg=none`/HS256-signed-with-public-key tokens → 401.
- Revoked key → 401 `api_key_revoked` immediately after revocation.
- Body over limit → 413; invalid JSON → 400 with OpenAI error envelope.
- Unsupported parameter for chosen provider → clear 400, or routed to a capable provider.

### 3.2 Routing and resilience (M2)

- Chaos on each provider → 200 from another; trace shows `chaos_failed` and `fallback_used`.
- Chaos on all providers → 503 `all_providers_unavailable`.
- Chaos never changes breaker state (assert Redis keys untouched).
- Chaos header ignored when the env flag is off.
- 503 then success on same provider → one retry, no fallback.
- 429 with `Retry-After` → immediate fallback, provider cooled down for that period, not breaker-tripped.
- TTFT timeout → fallback; total deadline respected across retries (never exceeds).
- Failure **after** first chunk sent → stream ends with error event + `[DONE]`, no duplicate content from another provider.
- 400 from provider → returned to client, no fallback, breaker untouched.
- Breaker: opens at threshold (rate and consecutive rules), not before min-calls; open → skipped; TTL expiry → half-open; only one concurrent probe; 3 successes close; probe failure doubles cooldown up to cap; state shared between two gateway app instances.
- Strategies: cheapest picks lowest estimated cost; fastest follows EWMA changes; best_quality follows scores; ties are deterministic.
- Capability filter: tool requests never routed to non-tool deployments.

### 3.3 Budgets and limits (M3)

- `rpm: N` → requests 1..N pass, N+1 → 429 with `Retry-After` and `X-RateLimit-*`; allowed again after the interval (time-machine).
- Separate keys of the same team have separate RPM counters.
- Budget: request rejected when `spent + reserved ≥ limit`; exact boundary values (limit − 1 µ₹, limit, limit + 1).
- 50 concurrent requests against a small budget: total spend ≤ limit + documented overshoot bound.
- Reservation released on provider failure, on client disconnect, and on crash (field TTL expiry).
- Settled cost equals provider `usage` × prices, integer-exact (hypothesis over token counts).
- Cached tokens priced at cached rate; cache hits cost 0 and record `saved_micro_inr`.
- Failed attempts that consumed tokens are billed; repair retry billed as a second attempt.
- Month rollover starts a fresh period.
- Token budget enforced independently of ₹ budget.

### 3.4 Semantic cache (M4)

- Exact repeat → `X-Tomato-Cache: exact`.
- Paraphrase above threshold → `semantic`; below threshold → miss.
- Same question, different team → miss (isolation).
- Same question, different system prompt / prompt version / earlier turns → miss (another key).
- Different numbers, IDs, amounts, negations, word order or key words → miss (telling words).
- Requests with tools, high temperature, or `no-cache` → never read or written.
- Error / `length` / schema-invalid responses are not stored.
- TTL expiry → miss.
- Cached answer replayed as valid SSE for stream callers.
- TEI timeout → semantic layer skipped, request still succeeds.

### 3.5 Guardrails (M5)

- Phone: `9876543210`, `+91 98765 43210`, `+91-98765-43210`, `09876543210`, `91 9876543210` → redacted; `1234567890`, `ORD-9876543210` → not redacted.
- Aadhaar valid Verhoeff (with/without spaces/hyphens) → redacted; invalid checksum → untouched.
- PAN valid holder-type char → redacted; invalid 4th char → untouched; lower-case input handled.
- Email variants incl. plus-addressing and subdomains.
- Same value twice → same placeholder; different values → different numbers.
- Devanagari digits `९८७६५४३२१०` and Hindi context → redacted.
- Redaction is idempotent (re-running on redacted text changes nothing).
- Provider request body (captured by respx) contains no raw PII; log output and trace rows contain no raw PII.
- `block` mode → 400 `pii_detected`.
- Blocked topic by keyword, by paraphrase (embedding), immediately after hook creation, and not triggered by unrelated text.
- Schema: valid first time → no repair; invalid → one repair → valid; invalid twice → 422 with errors; non-JSON text → repaired; validator compiled once per schema hash.

### 3.6 Prompt registry and evals (M6)

- Versions are immutable (update attempt rejected); version numbers monotonic per prompt under concurrent creation (DB constraint).
- Missing variable / extra variable / wrong type → 400.
- Promote moves label; gateway uses new version on the next request without restart; rollback restores; audit entries written.
- Variables with `{{` in values are not re-interpreted (no template injection).
- Eval run: results unique per (run, item, variant); worker crash mid-run → resume without duplicates; costs and latencies aggregated by one query; accuracy CI computed; judge model ≠ candidate model enforced.

### 3.7 Observability (M7)

- Every request (success, 4xx, 5xx, cache hit, blocked) produces exactly one trace (after dedup).
- Gateway responds normally when Redis stream `XADD` fails/timeouts (drop counter increments).
- Worker restart: pending messages claimed and inserted once (ReplacingMergeTree dedup).
- Poison message → DLQ after max deliveries.
- Dashboard p50/p95 match a known synthetic dataset; spend by team sums match trace sums.

### 3.8 Reference agent (M8)

- Eligible refund approved and recorded once (idempotency key replay → same refund).
- Expired window / already refunded / invalid reason → denied even if the model calls `issue_refund`.
- Amount above cap → escalation required.
- Customer A cannot read or refund customer B's orders (tool-level authorization).
- Max tool steps enforced.
- End-to-end conversation through the real gateway produces linked traces in one session.

### 3.9 Control plane and security

- RBAC: team viewer cannot create keys; team admin of team A cannot touch team B (IDOR checks on every ID route).
- Refresh-token rotation; reuse of an old refresh token revokes the family.
- Login throttling after N failures.
- CORS: allowed origin gets headers; other origins don't; gateway never returns `Access-Control-Allow-Origin`.
- Test hooks return 404 when the flag is off.
- Outbox: Redis down during team creation → projection delivered by relay after recovery.

---

## 4. Risk register

| Risk | Impact | Mitigation |
|---|---|---|
| Anthropic stream translation bugs (tool calls) | Loses M1 points under grader tests | Golden-file tests from recorded real streams; OpenAI SDK parses our output in tests |
| Graders' exact expectations unknown (status codes for blocked topic, budget) | Partial credit loss | Follow OpenAI conventions, clear `code` values, document choices in README |
| Provider cost during tests / evals | Budget overrun | Platform budgets on our own internal teams, small models for evals, mock provider in CI |
| Provider rate limits during grader chaos runs | Flaky failures | 3 providers, cooldown logic, fallback across tiers allowed for `auto` |
| Redis 8 / managed service feature gaps (`HEXPIRE`, Query Engine) | Design break in prod | Self-hosted Redis 8 containers in the demo; feature check at startup fails fast |
| Over-building the admin UI | Time sink | UI after core phases; forms over custom widgets; shadcn components |
| Live deployment instability during grading | Lost points everywhere | Health checks, restart policies, resource limits, pre-grading full suite run against live URL |

---

## 5. Deliverables checklist

- [ ] Public GitHub repo (created after unlock) with clean history and Odoo-style commit messages (coding guidelines §23).
- [ ] Live URL for gateway, admin UI, refund agent; test hooks enabled via env on that deployment.
- [x] README: overview, architecture diagram, quick start (`docker compose up`), env vars (in `.env.example`), how to call with the OpenAI SDK, design decisions (ADRs), **load-test numbers**, walkthrough answers, known limitations.
- [x] `docs/` (these files) + ADRs, plus `DEMO_SCRIPT.md` and `PRESENTATION.md`.
- [ ] Postman contract collection + CI run results.
- [ ] Test suite green in CI (unit, integration, e2e, contract). Locally: unit and integration green except the pub/sub test (item 9); e2e green on the server, 22 of 22 (item 6).
- [ ] Grafana dashboards + admin UI dashboard populated with real traffic.
- [x] Eval report: prompt v1 vs v2 × 2 models (on mock providers in the README; the real-model run is OPEN_QUESTIONS item 8).
- [x] Shadow comparison report.
- [x] MCP server (bonus): live at `/mcp`; it answers "which team spent the most yesterday?" on the demo data.
