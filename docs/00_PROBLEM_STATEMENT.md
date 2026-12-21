# 00 — Problem Statement

> Role: AI Engineer · Scale
> Project: **Tomato AI Platform — the LLM gateway 40 teams ship on**

This file keeps the original brief word for word (section 1), then explains what it really asks for (sections 2–5). Every other doc in this folder traces back to this one.

---

## 1. Original brief (verbatim)

### Overview

Tomato has 40 product teams calling 5 LLM providers directly. The bill is unpredictable. One provider outage took customer support down for 3 hours. Nobody knows which prompt version is live, and customer phone numbers leak into logs. Build Tomato's internal AI platform: an OpenAI-compatible gateway with routing, fallbacks, caching, guardrails, budgets, a prompt registry, evals and tracing. Then prove it by running a real agent on it.

### Architecture expected (multiple services)

- **Gateway (data plane):** OpenAI-compatible API, streaming and tool calls, on the hot path.
- **Control plane + admin UI:** teams, API keys, budgets, routing policies, prompt registry.
- **Async trace pipeline:** gateway → queue → trace store. Never blocks a request.
- **Eval runner:** background jobs that compare prompt versions and models.
- **Reference app:** a Tomato refund-resolution agent that only talks to LLMs through your gateway.

### Tech stack

Any. Suggested: Go, Node or Python for the gateway; Postgres for the control plane; Redis for limits and cache; a vector store (pgvector, Qdrant) for the semantic cache; ClickHouse, Postgres or OpenSearch for traces; a queue (Redis Streams, Kafka, SQS). At least 2 real LLM providers.

### Required contract

`POST /v1/chat/completions` (OpenAI-compatible, `stream: true` and `tools` supported), key in `Authorization: Bearer`. Chaos hook for our tests: the header `X-Tomato-Chaos: fail-provider=<name>` must make the gateway treat that provider as failing for that request.

Test hooks our automated tests use (keep them exactly; enable them with an env flag on your deployment):

- `POST /api/eval/team` with optional `{"rpm", "budget_inr", "blocked_topics"}` creates a team with one key and returns `{"api_key"}`.
- `GET /api/eval/providers` returns `{"providers": ["<name>", ...]}`: the names your chaos header accepts.
- Any model name your gateway does not know (we send `"model": "auto"`) must route by the team's policy.

Your GitHub repo must be public, created after the brief unlocks.

### Core requirements — Mandatory

| ID | Requirement |
|---|---|
| M1 | **Gateway:** chat completions with streaming (SSE) and tool calls across at least 2 providers behind one API. Per-team API keys. |
| M2 | **Routing and resilience:** per-route policy (cheapest, fastest, best quality). Automatic fallback on 429, 5xx and timeouts, with retries, backoff and a circuit breaker. With the chaos header on, requests must still succeed. |
| M3 | **Budgets and rate limits:** per-team token and ₹ budgets, per-key requests per minute, clear 429s. Usage accounting matches provider token counts. |
| M4 | **Semantic cache:** embedding-based, configurable similarity threshold and TTL, isolated per team, with a hit-rate metric. |
| M5 | **Guardrails:** PII redaction (phone, email, Aadhaar and PAN patterns) before the provider and in logs. A blocked-topics policy. JSON-schema output validation with one automatic repair retry. |
| M6 | **Prompt registry and evals:** versioned prompts with variables, eval datasets, and runs comparing prompt v1 versus v2 across 2 models on accuracy, latency and cost. Promote a version without a deploy. |
| M7 | **Observability:** a trace per request (route, provider, tokens, ₹, latency, cache hit, fallback). A dashboard with p50 and p95 latency, error rate and spend by team. |
| M8 | **Reference agent:** a refund agent with tools on a mock orders database, running through the gateway, with its traces visible. |

### Good to have

| ID | Requirement |
|---|---|
| G1 | Admin UI for teams, keys, budgets and policies. |
| G2 | Load test: 50 concurrent streams, gateway overhead p95 under 50 ms (provider time excluded). Numbers in the README. |
| G3 | Shadow traffic to a candidate model, with a comparison report. |

### Bonus

- An MCP server over the platform ("which team spent the most yesterday?").
- A/B routing with online metrics.
- PII detection for Hindi text.

### Evaluation checklist

| Area | What we look for | Points |
|---|---|---|
| Gateway API | OpenAI compatibility, streaming, tool calls | 15 |
| Routing and resilience | Policies, fallback, circuit breaker under our chaos tests | 15 |
| Budgets and limits | Correct accounting, enforcement, errors | 10 |
| Semantic cache | Hit rate, isolation, no wrong answers served | 8 |
| Guardrails | Redaction, policy, schema repair | 12 |
| Prompt registry and evals | Versioning, comparison runs, promotion | 12 |
| Observability | Async traces, dashboard, spend by team | 10 |
| Reference agent | Works end to end through the gateway | 8 |
| Engineering | Deployment, load test, docs, tests | 10 |
| Bonus | Any bonus feature, working live | +30 |

**Walkthrough will ask about:** where the hot path ends, how the circuit breaker opens and closes, how you stop the cache from serving a wrong answer, and what breaks first at 10x traffic.

---

## 2. What the brief actually means

| Pain the brief names | Root cause | Platform answer |
|---|---|---|
| "The bill is unpredictable" | Every team holds its own provider keys; nobody meters usage | Central gateway owns all provider keys; per-team ₹/token budgets; spend dashboard |
| "One outage took support down for 3 hours" | Each team is hard-wired to one provider | Routing policies + automatic cross-provider fallback + circuit breaker |
| "Nobody knows which prompt version is live" | Prompts live in application code | Prompt registry with immutable versions and a movable `production` label |
| "Phone numbers leak into logs" | Raw prompts are logged and sent to providers | PII redaction **before** the provider call and **before** anything is logged |

The grader is not looking for "a proxy that calls OpenAI". They are looking for a **platform** that a real company could run: separate services, a clear hot path, async side work, and correct behaviour under failure.

---

## 3. What the automated tests will most likely do

The test hooks show how they grade. Expect a harness that:

1. Calls `POST /api/eval/team` (sometimes with `rpm`, `budget_inr`, `blocked_topics`) and gets back a fresh `api_key`.
2. Calls `GET /api/eval/providers` to learn the provider names.
3. Points the **official OpenAI SDK** (or raw HTTP) at our base URL with `"model": "auto"`.
4. Checks:
   - normal and `stream: true` responses parse as standard OpenAI responses (`data: {...}\n\n` … `data: [DONE]\n\n`);
   - `tools` produce standard `tool_calls`, streamed and non-streamed;
   - `X-Tomato-Chaos: fail-provider=<each name>` still returns 200 from another provider;
   - with `rpm: N`, request N+1 inside a minute gets a **429** with a clear error body;
   - with a tiny `budget_inr`, requests start returning **429** once spent;
   - `usage` token counts equal what the provider reported;
   - a prompt containing a phone number / email / Aadhaar / PAN never reaches the provider (e.g. "repeat my phone number" must not echo it back);
   - a `blocked_topics` prompt is refused;
   - a repeated question is served from cache, and another team's identical question is **not** served from the first team's cache.

Design rule that follows from this: **a team created through the hook must be fully usable by the very next request** — no "eventually consistent in 5 seconds" setup.

---

## 4. Hard contract checklist (never break these)

- [ ] `POST /v1/chat/completions` — OpenAI request/response shape, `stream: true`, `tools`, `tool_choice`.
- [ ] `Authorization: Bearer <api_key>`.
- [ ] `X-Tomato-Chaos: fail-provider=<name>` — fails that provider **for that request only**.
- [ ] `POST /api/eval/team` → `{"api_key": "..."}`; body fields `rpm`, `budget_inr`, `blocked_topics` all optional.
- [ ] `GET /api/eval/providers` → `{"providers": [...]}`.
- [ ] Unknown model names (incl. `"auto"`) route by the team's policy.
- [ ] Test hooks only active when an env flag is set (`TOMATO_TEST_HOOKS_ENABLED=true`).
- [ ] Public GitHub repo, created after the brief unlocked.
- [ ] Live deployment reachable by the graders.

---

## 5. Our target

The brief is a take-home, but we build it to **production SaaS standard**: multi-tenant, secure by default, horizontally scalable, observable, tested, and documented. Scope is cut by **priority** (see `02_IMPLEMENTATION_PLAN.md`), never by quality.
