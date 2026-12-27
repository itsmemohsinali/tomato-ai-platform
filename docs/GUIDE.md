# Tomato AI Platform: the full guide

The complete reference: setup, every feature with its commands and API calls, results, walkthrough answers and limitations. The short overview is the [README](../README.md).

An internal AI platform for Tomato's product teams: one OpenAI-compatible LLM gateway in front of several providers, with routing and fallbacks, budgets, caching, guardrails, a prompt registry, evals and tracing.

> **Status:** every required part is built and tested, except the meaning-based half of blocked topics (M5b), which was measured and left out ([open question 7](OPEN_QUESTIONS.md)). Built: M1, M2, M3, M4, M5a, M6, M7, M8 and the good-to-haves G1 (Admin UI), G2 (load test) and G3 (shadow traffic). Everything here runs on **mock providers**: numbers that need real models, real Redis 8 or a deployed stack are marked, and the steps to get them are in [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 8–12.

## What is built

| Requirement | State | Where to read more |
|---|---|---|
| M1 Gateway (OpenAI API, streaming, tools, per-team keys) | ✅ | [Calling the gateway](#calling-the-gateway) |
| M2 Routing and resilience (policies, fallback, retries, circuit breaker, chaos header) | ✅ | [Routes and resilience](#routes-and-resilience) |
| M3 Budgets and rate limits | ✅ | [Budgets and rate limits](#budgets-and-rate-limits) |
| M4 Semantic cache | ✅ exact and meaning match | [Response cache](#response-cache) |
| M5 Guardrails | 🟡 PII, keyword topics, JSON repair built (M5a); topics by meaning (M5b) measured and left out | [Guardrails](#guardrails) |
| M6 Prompt registry and evals | ✅ | [Prompts](#prompts), [Evals](#evals) |
| M7 Observability (async traces, dashboard) | ✅ (Grafana cut for time) | [Traces](#traces), [Dashboard](#dashboard-and-trace-views) |
| M8 Refund agent | ✅ | [Refund agent](#refund-agent-reference-app) |
| G1 Admin UI | ✅ | [Admin UI](#admin-ui) |
| G2 Load test | ✅ met on the server: p95 35 ms at 50 streams | [Load test](#load-test-gateway-overhead) |
| G3 Shadow traffic | ✅ | [Shadow traffic](#shadow-traffic) |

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
    SW --> CH
```

The gateway's hot path touches only Redis and the providers: never Postgres or ClickHouse. Everything after the last byte (budget settlement, cache write, trace and shadow events) runs in the background and may fail without affecting the user. The design is in [the architecture](01_ARCHITECTURE.md).

## Documentation

| Doc | What it covers |
|---|---|
| [Guide](GUIDE.md) | This file: every feature in detail |
| [Problem statement](00_PROBLEM_STATEMENT.md) | The brief and the contract that must never break |
| [Architecture](01_ARCHITECTURE.md) | Services, request lifecycle, every requirement's design |
| [Implementation plan](02_IMPLEMENTATION_PLAN.md) | Phases, edge-case test catalogue, risks |
| [Tech stack](03_TECH_STACK.md) | Tools and what each one owns |
| [Coding guidelines](04_CODING_GUIDELINES.md) | Mandatory rules for all code |
| [Decision records](adr/) | Why key choices were made |
| [Final-day plan](FINAL_DAY_PLAN.md) | How M6–G3 were built, with each part's build result and test counts |
| [Open questions](OPEN_QUESTIONS.md) | What needs real keys, Redis 8, ClickHouse, TEI or a Docker host, and the steps once they exist |
| [Demo script](DEMO_SCRIPT.md) | A 10-minute click-by-click demo |
| [Presentation](PRESENTATION.md) | The presentation outline |

## Repository layout

```text
libs/tomato_common/      code shared by 2+ services (API keys, money, config contract, logging)
services/gateway/        data plane: OpenAI-compatible /v1/chat/completions
services/control_plane/  teams, keys, routes, budgets, catalog, test hooks; Alembic migrations
services/workers/        background workers: trace worker and shadow worker (Redis streams -> ClickHouse)
services/mcp_server/     read-only questions about the platform for AI apps (MCP)
services/mock_provider/  dev/test only: fake OpenAI + Anthropic APIs with programmable failures
apps/refund_agent/       reference app: refund agent over its own orders DB, LLM calls only via the gateway
apps/admin-ui/           Admin UI: Next.js + TypeScript + Tailwind + Recharts
infra/                   docker compose (+ test overlay), Dockerfile, Caddy, Redis config, ClickHouse schema, seeds
tools/loadtest/          load scripts: gateway overhead (G2), pages and read APIs
tests/e2e/               checks against the running compose stack
```

## Quick start (Docker)

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
uv run tomato-control generate-signing-key   # paste the output into .env
# add at least two provider API keys to .env
docker compose --env-file .env -f infra/docker-compose.yml up --build
```

The stack runs Postgres, two Redis instances (state, and the response cache), ClickHouse (schema applied on start), migrations, the catalog seed, the control plane, two gateway replicas, the trace worker, the Admin UI and Caddy on `http://localhost`.

### Demo data

```bash
docker exec tomato-control-plane-1 tomato-control delete-test-teams
docker exec tomato-control-plane-1 tomato-control seed-demo infra/seed/demo/teams.json
```

`seed-demo` creates twelve teams with keys, budgets and routes, and 30 days of **invented** requests for the dashboard and traces. Teams that already exist are skipped, so a second run adds nothing. `delete-test-teams` deletes only the teams made by the graders' hook `POST /api/eval/team` (found through the audit log), with their keys and traces; their keys stop working at once, so do not run it while someone is testing.

### On a server that already runs Nginx

Caddy does not need ports 80 and 443 of its own. Bind it to loopback in `.env` and let the existing Nginx forward one host name to it:

```bash
# .env
TOMATO_HTTP_BIND=127.0.0.1:8090
TOMATO_HTTPS_BIND=127.0.0.1:8453
TOMATO_SITE_ADDRESS=:80
# then, as root:
cp infra/nginx/tomato.conf.example /etc/nginx/sites-available/tomato   # set server_name
ln -s /etc/nginx/sites-available/tomato /etc/nginx/sites-enabled/ && nginx -t && systemctl reload nginx
certbot --nginx -d tomato.example.com
```

The stack's own Postgres and Redis are not published on the host, so they never clash with other services there. Every long-running container has a memory limit (about 10 GB in total at most; typically 3–4 GB in use), and all of them restart after a reboot.

## Calling the gateway

Any OpenAI SDK works; only the base URL and key change.

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost/v1", api_key="tmt_live_...")
reply = client.chat.completions.create(
    model="auto",  # or a catalog model id, or tomato-cheap / tomato-fast / tomato-best
    messages=[{"role": "user", "content": "Where is my order?"}],
    stream=True,
)
```

With `TOMATO_TEST_HOOKS_ENABLED=true`, `POST /api/eval/team` returns a fresh team key and `GET /api/eval/providers` lists provider names.

### Routes and resilience

Each team has named routes; send `X-Tomato-Route: <name>` to pick one (default: `default`). A route sets the strategy (`cheapest`, `fastest`, `best_quality`), an optional allow-list of deployments, `strict_model`, `max_attempts` and the timeouts. Create or change one without a deploy:

```bash
uv run tomato-control set-route <team-id> refund-agent \
  --policy '{"strategy": "fastest", "max_attempts": 3, "ttft_timeout_ms": 8000}'
```

`TOMATO_PREFERRED_PROVIDER=gemini` in `.env` makes one provider the first choice for every request that names no model: its best-ranked model is asked first, whatever the route's strategy, and the others follow in the strategy's order. A named model or an alias such as `tomato-cheap` is not affected. Unset, the strategy decides alone.

A provider that is out of credit, refuses the key or has retired the model does not fail the request: the next provider is asked. Only a mistake in the request itself comes back as a 400.

Failed calls are retried once on the same model (5xx, connection errors), then the next model is tried; a 429 moves on at once and pauses that provider for its `Retry-After`; a timeout moves on. A shared circuit breaker in Redis stops traffic to a failing provider on every replica and lets single probe requests test it again after a cooldown. Response headers `X-Tomato-Provider`, `X-Tomato-Model` and `X-Tomato-Attempts` show who answered and after how many calls.

With test hooks on, `X-Tomato-Chaos: fail-provider=<name>[,<name>]` makes the gateway treat those providers as failed for that one request (no network call, breaker untouched).

### Budgets and rate limits

Each API key can have a requests-per-minute limit, and each team a monthly ₹ and/or token budget (calendar month, India Standard Time). The test hook sets both (`{"rpm": 2, "budget_inr": 5}`); operators use the CLI, and the change applies on the next request:

```bash
uv run tomato-control set-budget <team-id> --inr 500 --tokens 2000000   # add --strict for a hard cap
uv run tomato-control clear-budget <team-id>
uv run tomato-control set-key-rpm <key-id> --rpm 60                     # or --none
```

Usage always comes from the provider and is returned to the caller unchanged; the ₹ charged is that usage × the model's prices (cached input and Anthropic cache writes at their own prices). A refused request gets a 429 that says why and when to retry:

```text
HTTP/1.1 429 Too Many Requests
Retry-After: 21
X-RateLimit-Limit-Requests: 60
X-RateLimit-Remaining-Requests: 0
X-RateLimit-Reset-Requests: 21s

{"error": {"message": "Rate limit of 60 requests/min exceeded for this API key. Retry after 21s.",
           "type": "rate_limit_error", "param": null, "code": "rate_limit_exceeded"}}
```

```json
{"error": {"message": "Monthly budget of ₹5.00 for this team is used up (December 2026). It resets on 1 January 2027 at 00:00 IST.",
           "type": "insufficient_quota", "param": null, "code": "budget_exceeded"}}
```

Concurrent requests cannot overspend: each one reserves its estimated cost in Redis before calling the provider and settles the real cost afterwards ([ADR-0005](adr/0005-budget-reservations-in-redis.md)).

### Response cache

A team that asks the same question again, in the same conversation and on the same route, gets the earlier answer at once and pays nothing for it. `X-Tomato-Cache` on every answer says what happened:

| Value | Meaning |
|---|---|
| `exact` | The same question word for word, served from the cache |
| `semantic` | The same question in slightly different words, served from the cache |
| `miss` | A provider answered, and the answer was kept if it was good |
| `bypass` | This request may not use the cache |

**How a reworded question is matched.** "How do I cancel my order?" also answers "Hi, how can I cancel my order please?". Two checks must both pass:

1. The words that carry the question are the same, in the same order. Numbers, names, negations and any word not on a short list of fillers count, so "order 4521" never gets the answer for "order 4512", nor "Delhi to Mumbai" the one for "Mumbai to Delhi".
2. The embedding model finds the two wordings at least as alike as the route's `threshold` (default 0.92, allowed 0.80 to 1).

Similarity alone is not safe: the model scores "before Diwali" and "after Diwali" 0.99 alike. The measurements are in [ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md). The price is that other key words ("delete" for "remove") ask the provider again.

- **Per team:** an answer is only ever served back to the team that paid for it. Another system prompt, earlier turn, route, model, number or sampling setting is another entry.
- **Never cached:** requests with tools, images, `response_format`/logprobs, a `temperature` above 0.3, `X-Tomato-Cache-Control: no-cache` or the chaos header. Answers that were cut short (`length`), failed, interrupted or empty are never kept.
- **Limits still apply:** a cached answer counts against the key's requests per minute, and a team whose budget is used up gets no answers, cached or not. A hit costs ₹0; its trace records what it saved (`saved_micro_inr`).
- **Per route:** answers expire after the route's TTL (default 1 hour, allowed 1 minute to 1 week); a route can turn the cache off, keep only word-for-word matches (`semantic: false`), change the threshold, or allow high temperatures.

```bash
uv run tomato-control set-route <team-id> default --policy '{"cache": {"ttl_s": 600}}'
uv run tomato-control set-route <team-id> creative --policy '{"cache": {"enabled": false}}'
uv run tomato-control set-route <team-id> legal --policy '{"cache": {"semantic": false}}'
```

The cache lives in its own Redis (`TOMATO_REDIS_CACHE_URL`), which evicts old entries and keeps nothing on disk. Without that setting the cache is off. If the cache Redis is slow or down, requests are answered normally. The embedding model (`multilingual-e5-small`) runs in the `embeddings` container, which only the gateways can reach (`TOMATO_TEI_URL`); without it, or when it is slow, only word-for-word repeats are matched. Its first start downloads about 490 MB. Hit rate per team comes from the gateways' internal Prometheus port (`TOMATO_METRICS_PORT`, never routed by Caddy): `sum by (team) (rate(cache_requests_total{result="hit"}[5m])) / sum by (team) (rate(cache_requests_total{layer="exact"}[5m]))` (the `semantic` layer is asked only after an exact miss, so it is left out of the total). It is also in ClickHouse, per minute: `sum(exact_hits + semantic_hits) / sum(requests)` from `traces_minute`. A trace shows how alike the two questions were (`cache_similarity`).

### Guardrails

**Personal data never reaches a provider.** Phone numbers (India), emails, Aadhaar numbers (checksum-verified) and PAN numbers are replaced with placeholders such as `[PHONE_1]` before the request is sent, cached, traced or logged. The same number gets the same placeholder throughout a conversation. Placeholders are never turned back into the real values, so "repeat my phone number" gets `[PHONE_1]` back ([ADR-0007](adr/0007-pii-placeholders-are-never-restored.md)). A route can refuse such requests instead (`400 pii_detected`). Every service's logs run the same redaction.

**Blocked topics.** A team's blocked topics are refused with `400 blocked_topic` before any cost: whole words and phrases, any case, simple plurals, in the customer's messages (not the team's own system prompt). Topics asked in other words are not caught; add related words such as `vote` or `election` to the list.

**JSON answers are checked.** With `response_format` `json_schema` (or `json_object`), the answer is checked before it is sent. A broken answer gets one automatic repair call; `X-Tomato-Schema` says `valid` or `repaired`. Still broken → `422 schema_validation_failed` with the errors. Both calls are billed, and the returned `usage` is their sum. A streamed JSON request gets the checked answer replayed as a stream. A broken schema is refused with `400` before any call.

```bash
uv run tomato-control set-blocked-topics <team-id> --topic politics --topic "crypto trading"
uv run tomato-control set-route <team-id> default --policy '{"guardrails": {"pii_mode": "block"}}'
uv run tomato-control set-route <team-id> strict-json --policy '{"guardrails": {"schema_repair": false}}'
```

Counts per team are on the internal metrics port: `pii_redactions_total{team,type}`, `topic_blocks_total{team}`, `schema_checks_total{team,result}`.

### Prompts

A team keeps its prompts in the registry and calls them by name. A saved version never changes; a label (`production`, `canary`, …) points at one version, and moving it changes what the next request uses, with no deploy.

```bash
curl http://localhost/v1/chat/completions \
  -H "Authorization: Bearer $TOMATO_API_KEY" \
  -H "X-Tomato-Prompt: support@production" \
  -d '{"model": "auto", "messages": [], "tomato_variables": {"brand": "Tomato", "order_id": 4521}}'
```

`support` alone means `support@production`; `support@v2` pins a version. The variables are checked against the version's schema (`400 prompt_variables_invalid` lists what is wrong), placed into the template, and then go through the same personal-data redaction as any message. Unknown prompts, labels or versions are `400 prompt_not_found`. `X-Tomato-Session-Id` groups one conversation's calls in the traces.

Prompts are managed through the control plane's admin API, which is only mounted when `TOMATO_ADMIN_TOKEN` (32+ characters) is set. Every change is written to the audit log in the same transaction:

```bash
uv run tomato-control create-team --name "Support" --rpm 600 --budget-inr 5000   # prints the key once
H="Authorization: Bearer $TOMATO_ADMIN_TOKEN"
curl -X POST http://localhost/api/v1/teams/$TEAM_ID/prompts -H "$H" -d '{"name": "support"}'
curl -X POST http://localhost/api/v1/prompts/$PROMPT_ID/versions -H "$H" -d @version.json
curl -X PUT http://localhost/api/v1/prompts/$PROMPT_ID/labels/production -H "$H" -d '{"version": 2}'
curl http://localhost/api/v1/audit -H "$H"
```

### Evals

Compare prompt versions across models on a dataset, then promote the winner. Each eval call goes through the gateway as your team (traced, costed and budgeted like any call), pinned to one model, with the cache off.

```bash
H="Authorization: Bearer $TOMATO_ADMIN_TOKEN"
curl -X POST "http://localhost/api/v1/teams/$TEAM_ID/datasets?name=refund-cases" -H "$H" \
  --data-binary @infra/seed/evals/refund-cases.jsonl
curl -X POST http://localhost/api/v1/eval-runs -H "$H" -d '{
  "dataset_id": "...", "prompt_id": "...", "versions": [1, 2],
  "deployments": ["openai/gpt-4.1-mini", "anthropic/claude-haiku-5-5"],
  "scorer": {"type": "json_fields_match", "fields": ["decision", "amount_inr"]}}'
curl http://localhost/api/v1/eval-runs/$RUN_ID -H "$H"          # per variant: accuracy (95% interval), p50/p95, ₹, errors
curl "http://localhost/api/v1/eval-runs/$RUN_ID/items?limit=20" -H "$H"   # every variant's answer, side by side
curl -X POST http://localhost/api/v1/eval-runs/$RUN_ID/resume -H "$H"   # re-queue jobs with no result
```

Each dataset line is `{"variables": {...}, "expected": ..., "tags": [...]}`. The whole file is checked before anything is stored, and a bad line is named in the error. Scorers: `exact_match`, `json_fields_match` (with a number `tolerance`), `regex`, `numeric_tolerance`. The `eval-worker` service answers the jobs; a stopped worker loses nothing, because a job stays queued until its result is stored and a result is stored once. `infra/seed/evals/` has a ready-made refund-decision prompt (two versions) and 30 cases.

### Refund agent (reference app)

A customer-support agent that uses the platform like any team: every LLM call goes through the gateway with its route, prompt and session id. The money rules (48-hour window, valid reason, never more than the order total, above ₹1,000 only by escalation, one refund per idempotency key) are enforced in code, whatever the model asks. A chat is bound to one customer, so other customers' orders are "not found".

Next to a running stack, one command creates its team, route, prompt and sample orders, saves its key in `.env`, starts it and asks it one question. It is safe to run again:

```bash
bash infra/start-agent.sh
```

Talk to it on the **Agent chat** page of the Admin UI, or over HTTP on the same machine:

```bash
curl -X POST localhost:8010/agent/sessions -d '{"customer_id": "CUST-01"}' -H 'Content-Type: application/json'
curl -X POST localhost:8010/agent/sessions/$SESSION/messages -H 'Content-Type: application/json' \
  -d '{"text": "My order TMT-2001 came very late. Please refund ₹200."}'
# -> reply, tool steps, escalated, and the gateway trace id of every LLM call
curl localhost:8010/agent/sessions/$SESSION                  # the stored conversation
```

`tomato-refund-agent seed` loads 20 customers and 61 orders (safe to run again); the demo cases are listed in `infra/seed/agent/README.md`. The agent listens on this machine only: it has no customer sign-in.

### Traces

Every request (served, refused or failed) leaves one trace event: route, strategy, every attempt, the provider and model that answered, tokens, ₹ cost, latency, time to first token, the cache result with the ₹ a hit saved, and the guardrail results (personal data counts per type, never values; the blocked topic; the JSON check result), and the prompt name, version and label and the session id when used. The gateway appends it to a Redis stream after the response; the trace worker (`tomato-workers trace`) writes batches into ClickHouse (`traces`, plus the per-minute rollup `traces_minute`). If the worker or ClickHouse is down, requests are unaffected and events wait in the stream. `X-Tomato-Trace-Id` on every response names the request's trace.

### Dashboard and trace views

The control plane reads the trace store for the admin UI (admin token required; set `TOMATO_CLICKHOUSE_URL`, otherwise these answer 503 and everything else works):

```bash
H="Authorization: Bearer $TOMATO_ADMIN_TOKEN"
curl "http://localhost/api/v1/dashboard?hours=24" -H "$H"        # by team + all teams + hourly: p50/p95, error rate, ₹ spend, tokens, cache hit and fallback rates
curl "http://localhost/api/v1/traces?team_id=$TEAM_ID&status=server_error&limit=50" -H "$H"   # newest first, with the total; page=2 for the next page
curl "http://localhost/api/v1/traces/$TRACE_ID" -H "$H"         # one request with every provider attempt
curl "http://localhost/api/v1/sessions/$SESSION_ID" -H "$H"     # one conversation (or eval run) in order, with totals
```

Dashboard figures come from the per-minute rollup, so a 30-day view stays fast; money is in integer micro-INR.

### Shadow traffic

A route can name a **shadow candidate**: a model that gets a sampled copy of the route's real requests, so it can be compared with production before anyone switches to it. The user is never affected: the copy is made after their answer is sent, and the candidate's answer is shown to no one.

```bash
H="Authorization: Bearer $TOMATO_ADMIN_TOKEN"
curl -X PUT "http://localhost/api/v1/teams/$TEAM_ID/routes/default" -H "$H" -H "Content-Type: application/json" \
  -d '{"candidates": ["openai/gpt-4.1-mini"], "shadow": {"deployment": "anthropic/claude-haiku-5-5", "sample_rate": 0.1}}'
curl "http://localhost/api/v1/shadow?hours=24&team_id=$TEAM_ID" -H "$H"   # per route and candidate, with 5 sample pairs
```

- **What is copied:** successful, complete text answers that came from a provider. Cache hits, errors, cut-off streams, tool-call answers and JSON-format requests are not copied (a JSON answer would need the same schema check on the candidate to be comparable). The request is copied as the provider saw it: prompt rendered, personal data already redacted. A copy over 64 KB is skipped.
- **The replay:** the shadow worker (`tomato-workers shadow`, compose profile `shadow`) replays each copy on the candidate through the gateway, as the internal `platform-shadow` team (`TOMATO_SHADOW_API_KEY`), with the response cache off. So replays are traced and billed to the platform team, never to the product team, and a replay is never copied again.
- **The report** (also the Admin UI's *Shadow traffic* screen): pairs, the candidate's error rate, p50/p95 latency and ₹ cost of both sides with the difference (candidate minus production, over the pairs the candidate answered), agreement (same words in the same order, case and punctuation ignored), the mean word overlap, and the latest sample pairs. Answers are stored with personal data redacted, cut to 4,000 characters, for 30 days.
- **Not built here:** the architecture's embedding similarity and LLM-judge preference need the embedding server and real models (OPEN_QUESTIONS items 11 and 8). With mock providers, agreement only shows that the pipeline works.

### Load test (gateway overhead)

The gateway measures its own overhead in the histogram `gateway_overhead_seconds{stream}` on the internal metrics port: the time from a request arriving to its first byte going back, minus the time spent waiting on providers (every attempt, failed ones included, and the backoff between them). For a cache hit it is the whole request. Only successful answers are counted.

`tools/loadtest/stream_load.py` runs N streaming clients for a fixed time against mock providers that send their first chunk after a fixed 200 ms. Each client sends its next request as soon as the last one ends, and each message is unique so the cache never answers. It reports the gateway histogram (scraped before and after the run) and, as an independent cross-check, each client's time to the first content chunk minus 200 ms. The cross-check also includes the network, the load script itself and the mock provider, so it is an upper bound.

```bash
uv run python tools/loadtest/stream_load.py --api-key "$KEY" --mock-url http://127.0.0.1:8101 \
  --concurrency 50 --duration-s 60   # gateway on :8002, metrics on :9101 (the defaults)
```

Useful options: several addresses after `--gateway-url` and `--metrics-url` (one per gateway process), `--pause-ms` (average wait between a client's requests), `--answer-words` (long answers at a real model's speed), `--brief` (one line).

**On the server:** `bash infra/loadtest.sh` builds a temporary copy of the stack (its own Compose project, network and volumes, fake providers, two gateways, real Redis), measures it and removes it. A live stack on the same machine is not touched, but shares the CPU for about two minutes.

**Server results (2026-12-27): the 50 ms target is met.** 4 CPU cores shared with the live stack, Redis 8, uvloop.

| Load on two gateways | Throughput | Errors | Overhead p50 | p95 | p99 |
|---|---|---|---|---|---|
| 1 stream, no pause | 4.8 req/s | 0 | 3.9 ms | 5.9 ms | 7.6 ms |
| 10 streams, no pause | 47 req/s | 0 | 4.8 ms | 11.6 ms | 33.5 ms |
| 50 streams, 200-word answers | 9.1 req/s | 0 | 5.6 ms | 18.9 ms | 30.0 ms |
| **50 streams, no pause** | 209 req/s | 0 | 10.5 ms | **35.3 ms** | 125 ms |

No trace was lost.

**Local results (2026-12-27). These are not production numbers.** Windows 11, AMD Ryzen, 12 logical CPUs, Python 3.13, no uvloop. Everything on one machine, with **the stand-in Redis (fakeredis, single-threaded Python), not Redis 8**.

| Load on two gateways | Throughput | Errors | Overhead p50 | p95 | p99 |
|---|---|---|---|---|---|
| **50 users, about 1 s between questions** | 37 req/s | 0 | 8.8 ms | **19.8 ms** | 31.8 ms |
| **60 users reading 200-word answers** (about 50 streams open at once) | 6.4 req/s | 0 | 8.6 ms | **28.2 ms** | 47.7 ms |
| 1 stream, no pause | 4.5 req/s | 0 | 7.2 ms | 13.0 ms | 16.6 ms |
| 10 streams, no pause | 40 req/s | 0 | 26 ms | 49.1 ms | 81 ms |
| 25 streams, no pause | 80 req/s | 0 | 55 ms | 197 ms | 245 ms |
| 50 streams, no pause | 117 req/s | 0 | 91 ms | **249 ms** | 844 ms |

What this shows:
- **Normal use meets the target.** 50 users who pause about a second between questions, or about 50 long answers streaming at once, stay under 50 ms at p95.
- **50 clients that never pause miss it here** (p95 249 ms). They ask for about 250 requests a second. The stand-in Redis was 88% busy with two gateways, so it limits this case; with real Redis the server stays at 35 ms (above).
- No request failed at any level.

What the load test found, and the fix:

| Found | Fix | Before → after |
|---|---|---|
| A third of the gateway's CPU went into httpx's connection pool, which checks every open connection on every call | Provider calls use the aiohttp transport under the same httpx client. It speaks HTTP/1.1, not HTTP/2 | One gateway at 50 non-stop streams: about 80 → 120–150 req/s |
| Under a burst, traces were lost: the background write gave up after 50 ms | It waits up to 2 s; the caller never waits for it | 4,688 traces stored for 4,861 requests → 4,027 for 4,027 |

### Load test (pages and read APIs)

`tools/loadtest/read_load.py` opens a list of paths with N readers. It was run on 527,000 traces over about 50 days, 1,512 teams and 50,000 audit entries:

| Load | Result |
|---|---|
| 10 non-stop readers on 20 control plane paths | No failures. Lists and details: p95 73–146 ms. Dashboard and trace list: 60–155 ms with one reader, about 1 s with ten |
| 10 non-stop readers on 12 Admin UI pages | No failures. Most pages p95 130–250 ms; dashboard and trace list under 900 ms |
| Everything together: 50 chat users (40 req/s), 3 non-stop Admin UI readers, trace writing | No failures; gateway overhead p95 33 ms |

The dashboard and trace figures with ten readers are pessimistic: the ClickHouse stand-in (chDB) answers one query at a time, a ClickHouse server answers many.

## MCP server (ask from an AI app)

An AI app connected to `/mcp` can answer questions such as "which team spent the most yesterday?" or "how much of Customer Support's budget is left?". Every tool only reads. Money is in rupees and days are Indian days. Prompts and answers are not stored, so they cannot be read here either.

| Tool | Answers |
|---|---|
| `spend_by_team` | Which teams spent the most in a period |
| `spend_by_day` | Spend, requests, failures and speed per day, for one team or all |
| `team_report` | One team's usage and its share of this month's budget |
| `problem_requests` | The latest failed requests, or the slowest |
| `request_details` | One request: every provider tried, cost, speed, cache |
| `provider_health` | Whether each AI provider is ready |
| `list_teams` | Finds teams by name |

It is off by default. To start it:

```bash
# .env: TOMATO_ADMIN_TOKEN must be set already
TOMATO_MCP_TOKEN=<a new token>            # python3 -c "import secrets; print(secrets.token_urlsafe(32))"
TOMATO_MCP_PUBLIC_HOST=gateway.example.com

docker compose --env-file .env -f infra/docker-compose.yml --profile mcp up -d --build --no-deps mcp-server
```

Connect Claude Code (any MCP client that can send a header works):

```bash
claude mcp add --transport http tomato https://gateway.example.com/mcp --header "Authorization: Bearer <TOMATO_MCP_TOKEN>"
```

A missing or wrong token gets `401`. A host name other than `TOMATO_MCP_PUBLIC_HOST` gets `421`. Design: [architecture §5.20](01_ARCHITECTURE.md); plan: [MCP_PLAN.md](MCP_PLAN.md).

## Admin UI

`apps/admin-ui` (Next.js App Router, TypeScript, Tailwind, Recharts). Caddy serves it at `/`; sign in
with `TOMATO_ADMIN_USERNAME` and `TOMATO_ADMIN_PASSWORD` (both read only by the UI's server).

| Screen | What it does |
|---|---|
| Dashboard | Requests, error rate, p50/p95, ₹ spend and cache savings, tokens, cache hit and fallback rates: all teams, the 50 teams that spend most, per hour (1 h to 30 d) |
| Traces | List with team / route / status / time filters and paging; one trace with every provider attempt; a session (agent conversation or eval run) in order with totals |
| Prompts | Versions side by side, labels, promote and roll back, new version (validated by the server) |
| Evals | JSONL dataset upload, run form (versions × models, scorer), report with accuracy and 95% interval, latency and cost charts, per-item results with trace links, promote the winner |
| Teams & keys | Search and page through teams, create one (its key is shown once). A click on a team opens its page: API keys (new key, RPM, revoke), monthly budget, blocked topics, and each route as a form, with timeouts, allowed models and shadow traffic under "More settings" |
| AI providers | Each provider's status (ready, no key, paused, failing, turned off), whether its key is set, its models and prices, and a button that makes one free call to test the key. Keys are never shown and are changed in `.env` |
| Shadow traffic | Each route's shadow candidate against production: agreement, Δ p50/p95 latency, Δ ₹ cost, error rate and the latest sample pairs (with team / route / time filters) |
| Agent chat | Chat with the refund agent as a demo customer; every turn links to its traces and the session view |
| Audit log | Every admin change, newest first |

How the token is kept safe: the sign-in route compares the username and password in constant
time, then checks the server's own `TOMATO_ADMIN_TOKEN` against `/api/v1/whoami` and stores it in
an httpOnly, SameSite=Strict cookie (Secure over https). Pages fetch on the server; browser-side
writes go to the UI's own `/bff/*` routes, which add the token and refuse requests from another
origin. The token never reaches page JavaScript, and the control plane needs no CORS for the UI.
Responses carry a CSP with `frame-ancestors 'none'`, `nosniff` and a referrer policy.

Every screen takes its look from the design tokens in `src/app/globals.css` and the components in
`src/components/ui`; lint refuses raw form and table elements in screens, so one change there
reaches all of them.

The menu has a light / dark switch. The choice is kept in a cookie; without one, the screens follow
the system. Every colour token in `globals.css` holds both themes.

Settings (server-side only): `TOMATO_CONTROL_PLANE_URL` and `TOMATO_AGENT_URL`. On a public demo, `TOMATO_UI_SHOW_TEST_LOGIN=true` prints the username and
password on the login page with a button that uses them; anyone who opens the page can then sign in,
so it is off by default. Local development:

```bash
cd apps/admin-ui && npm ci
TOMATO_CONTROL_PLANE_URL=http://127.0.0.1:8001 TOMATO_AGENT_URL=http://127.0.0.1:8010 npm run dev
npm run lint && npm run typecheck && npm run format:check && npm run build
```

The team and key screens use these admin endpoints (all audited, all need the admin token):
`GET/POST /api/v1/teams`, `GET /api/v1/teams/{id}`, `PUT/DELETE /api/v1/teams/{id}/budget`,
`PUT /api/v1/teams/{id}/blocked-topics`, `PUT/DELETE /api/v1/teams/{id}/routes/{name}`,
`POST /api/v1/teams/{id}/keys`, `PUT /api/v1/keys/{id}/rpm`, `POST /api/v1/keys/{id}/revoke`,
`GET /api/v1/deployments`. `GET /api/v1/teams?limit=50&q=` returns one page by name and `total`, the number of
teams on all pages; `page=2` is the next one. Traces, eval runs, eval items and the audit log page the
same way. `GET /api/v1/team-names?q=` serves the team pickers. Revoking a key makes the gateway answer `401 api_key_revoked` from the
next request.

`GET /api/v1/providers` and `POST /api/v1/providers/{name}/check` serve the AI providers screen. Only
the gateway holds provider keys, so the control plane asks it over the internal network
(`TOMATO_GATEWAY_URL`, set in the compose file); Caddy does not expose the gateway's `/internal/*`.
The answer says whether a key is set, never the key.

## Test results

- **816 tests pass** (unit and integration, run against a real Postgres 18, the local stand-in Redis and the ClickHouse engine). One known failure needs real Redis: pub/sub between processes (`test_team_update_pushed_over_pubsub_applies_without_restart`, [open question 9](OPEN_QUESTIONS.md)).
- `ruff format`, `ruff check` and `mypy --strict` are clean on every Python package; the Admin UI passes format, lint, typecheck and `next build`. Migrations go down and up again cleanly.
- The team list reads one page from an index: with 100,000 teams, the first page takes about 0.2 ms in Postgres, the very last about 16 ms, and the total about 10 ms. A name search that matches almost nothing reads the whole index (about 30 ms).
- **End-to-end tests on the server, 22 of 22** (`bash infra/e2e.sh`, 2026-12-27): the full Docker stack with fake providers, real Redis 8 and ClickHouse, and the real embedding model.
- **Live run, 84 of 84 checks** with every service running: two gateway replicas, control plane, trace, eval and shadow workers, the refund agent, the Admin UI and mock providers. It covers the graders' contract on both replicas (hooks, OpenAI SDK, streaming, tool calls, chaos on each provider, RPM and budget 429s, provider token counts, PII, blocked topics, cache isolation, JSON repair), prompts and promote, an eval run, the agent (approve, deny, escalate, another customer's order, a provider outage), the dashboard and trace views, every Admin UI screen, shadow traffic, a load run, and **no phone number, email, Aadhaar or PAN in any service log**.

Eval run from that live check (`refund-decision`, 30 cases, **mock providers**; the mock follows the refund rules, so these numbers show that the pipeline works, not how good a real model is):

| Prompt | Model | Accuracy (95% interval) | p50 / p95 latency | Cost of 30 cases |
|---|---|---|---|---|
| v1 | anthropic/claude-haiku-5-5 | 60% (42–75%) | 77 / 125 ms | ₹0.0082 |
| v1 | openai/gpt-4.1-mini | 60% (42–75%) | 73 / 109 ms | ₹0.0285 |
| v2 | anthropic/claude-haiku-5-5 | **100%** (89–100%) | 79 / 128 ms | ₹0.0082 |
| v2 | openai/gpt-4.1-mini | **100%** (89–100%) | 88 / 136 ms | ₹0.0285 |

## Walkthrough answers

- **Where does the hot path end?** At the last byte sent to the client (`data: [DONE]` for a stream). Before it: key check, in-memory config, prompt rendering, PII redaction, topic check, one Redis round trip (revocation, RPM, budget reservation, breaker states, cache lookup) and the provider call. After it, in the background with timeouts: budget settlement, breaker and latency updates, cache write, the trace event and the shadow copy. Postgres and ClickHouse are only touched by other processes.
- **How does the circuit breaker open and close?** Shared in Redis per provider, so every replica sees the same state. It opens at 50% failures over at least 10 calls in 30 s, or 5 failures in a row. "Open" is a key with a TTL, so it turns half-open when the key expires, with no timer. In half-open one request at a time wins a probe slot; 3 successes close it, one failure opens it again with double the cooldown (up to 5 minutes). 429s pause the provider for its `Retry-After` instead; client errors and chaos-injected failures never count.
- **How do you stop the cache from serving a wrong answer?** The key covers the team, route, models, settings and all earlier turns, so another team, prompt version or conversation is another entry. A reworded question matches only if its telling words are the same and in the same order, and the embedding model also finds the two wordings alike (0.92 by default). We measured why: similarity alone gives "Monday to Friday" and "Friday to Monday" 0.9996. With both checks, none of 133 look-alike pairs is served. Tool calls, images, JSON formats, high temperatures, cut-off, failed or empty answers are never cached, entries expire, and any request or route can opt out.
- **What breaks first at 10x?** The providers' rate limits on our shared accounts, then the single Redis-state node. The fixes: several keys per provider and more providers per tier, then Redis Cluster sharded by team (keys are already hash-tagged by team) with budget leasing for very busy teams. Gateways are stateless, so they scale by replicas; Postgres is off the hot path. Locally, one Windows gateway process saturates at about 50 requests a second (see the load test).

## Known limitations

- **Mostly mock providers.** Chat, streaming, tool calls and the refund agent were checked with real Gemini on the live gateway (2026-12-27). Eval accuracy, shadow agreement and the load test come from mocks: they prove the plumbing, not quality ([open question 8](OPEN_QUESTIONS.md)).
- **The refund agent does not check that a "missing" item was part of the order.** It believes the customer about the item; the refund still never exceeds what the order allows.
- **Blocked topics by meaning (M5b)** were measured and left out: the model refused normal questions such as "Do you sell non alcoholic drinks?" for `alcohol` (question 7).
- **Config push between running gateways** needs real Redis pub/sub. Locally a promote reaches a gateway that has not cached the team at once; an already-warm gateway gets it after a restart or `project-all` (question 9).
- **Still to do on the server:** the security scans (question 12).
- **Cut for time:** admin users and roles (one admin token instead), the outbox relay, the judge and embedding eval scorers, Grafana dashboards, a prompt diff view, A/B routing, the Postman collection and the JWKS endpoint. The list with what happens instead is in [FINAL_DAY_PLAN.md §6](FINAL_DAY_PLAN.md).
- OpenAI is listed as a provider but has no key on the live site.

## Development

```bash
uv sync                                   # install everything
uv run ruff format . && uv run ruff check .
uv run mypy libs/tomato_common/src services/gateway/src services/control_plane/src services/mock_provider/src services/workers/src services/mcp_server/src apps/refund_agent/src
uv run pytest                             # integration tests need Docker; they skip without it
```

Integration tests start Postgres, Redis and ClickHouse containers. To run them against stores you already have (disposable ones: tests truncate, flush and recreate them), set `TOMATO_TEST_DATABASE_URL`, `TOMATO_TEST_REDIS_URL`, `TOMATO_TEST_CLICKHOUSE_URL` (`http://user:password@host:8123`) and `TOMATO_TEST_ORDERS_DATABASE_URL` (the refund agent's tests).

End-to-end checks (resilience, limits, traces, cache, guardrails, MCP server) against the full stack with fake providers. On any Docker host, also next to a live stack, this runs them in a temporary copy and removes it:

```bash
bash infra/e2e.sh
```

By hand, on a machine without a live stack:

```bash
docker compose --env-file .env -f infra/docker-compose.yml -f infra/docker-compose.test.yml up -d --build
TOMATO_E2E_BASE_URL=http://localhost TOMATO_E2E_MOCK_URL=http://localhost:8100 \
TOMATO_E2E_CLICKHOUSE_URL=http://tomato:<CLICKHOUSE_PASSWORD>@localhost:8124/tomato \
  uv run pytest tests/e2e
```
