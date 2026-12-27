# Presentation outline

About 20 minutes plus questions. One slide per heading; the bullets are what the slide shows, and the quoted line is what to say. The live demo ([DEMO_SCRIPT.md](DEMO_SCRIPT.md)) goes between "Results" and "Trade-offs", or replaces "Results" if time is short.

---

## 1. The problem (1 min)

- 40 product teams call 5 LLM providers directly.
- The bill is unpredictable, and one provider outage took support down for 3 hours.
- Nobody knows which prompt version is live, and customer phone numbers leak into logs.

> "Each of these has one root cause: every team owns its own provider keys and prompts. The fix is one platform in the middle that every team calls the way they already call OpenAI."

| Pain | Platform answer |
|---|---|
| Unpredictable bill | Central gateway holds all provider keys; per-team ₹ and token budgets; spend by team |
| Outage = downtime | Routing policies, automatic fallback, a circuit breaker shared by all replicas |
| Which prompt is live? | Prompt registry: immutable versions, a movable `production` label, audit log |
| Phone numbers in logs | Redaction before the provider, the cache, the traces and the logs |

## 2. Architecture (2 min)

Use the diagram from the README ("How it fits together") or [architecture §2](01_ARCHITECTURE.md).

- **Data plane:** the gateway (FastAPI, stateless, any number of replicas).
- **Control plane:** teams, keys, budgets, routes, prompts and evals in Postgres, projected into Redis for the gateway.
- **Async side:** Redis Streams → trace worker → ClickHouse; the eval and shadow workers call **through the gateway**, so their traffic is traced and billed like everyone else's.
- **Reference app:** the refund agent, an ordinary team of the platform.
- **Admin UI:** Next.js; it talks only to the control plane, and the admin token never reaches the browser's JavaScript.

> "The rule that shaped everything: the gateway touches only Redis and the providers. Postgres and ClickHouse can go down and requests keep flowing."

## 3. The hot path (2 min)

From [architecture §4.1](01_ARCHITECTURE.md), as a numbered strip:

1. Parse.
2. Verify the key (Ed25519 JWT, in memory).
3. Team config from memory.
4. Render the prompt.
5. Redact PII and check topics.
6. **One** pipelined Redis round trip: revocation, RPM, budget reservation, breaker states, cache lookup.
7. Provider call with retries and fallback, streamed through.
8. **Last byte. The hot path ends here.**
9. Background: settle the budget, breaker and latency stats, cache write, trace event, shadow copy.

> "Everything after the last byte may fail without the user noticing: it has timeouts, it is counted, and it never blocks."

## 4. The four walkthrough questions (5 min)

**Where does the hot path end?** At the flush of the last byte (`data: [DONE]`). After that, only a few pipelined Redis commands in the background; durable work happens in other processes reading Redis Streams.

**How does the circuit breaker open and close?**
- Per provider, in Redis, so every replica agrees.
- Opens at ≥ 50% failures over ≥ 10 calls in 30 s, or 5 failures in a row.
- "Open" is a key with a TTL, so it becomes half-open by itself, with no timer.
- One probe at a time (`SET NX`); 3 successes close it, and one failure reopens it with double the cooldown (max 5 min).
- 429s pause the provider for its `Retry-After` instead; client errors and chaos failures never count.
- The live check: a breaker opened on one replica was honoured by the other and closed again by probes.

**How do you stop the cache from serving a wrong answer?**
- Keyed by team, route, model settings and the whole conversation.
- Another team, prompt version, earlier turn or number is another entry.
- Never cached: tool calls, images, JSON formats, high temperature, cut-off, failed or empty answers.
- A hit is free, but it still counts against RPM and a spent budget.
- A reworded question needs the same telling words in the same order **and** a similar embedding (0.92). Measured: similarity alone scores "Monday to Friday" / "Friday to Monday" 0.9996; with both checks, 0 of 133 look-alikes are served.

**What breaks first at 10x?**
1. Provider quotas on our shared accounts: pool keys, add providers per tier, raise the cache hit rate.
2. The single Redis-state node: Redis Cluster sharded by team (keys already hash-tagged), budget leasing for hot teams.
3. Gateway CPU: add replicas (stateless).
4. Postgres is not on the list: it is off the hot path.

## 5. Results (2 min)

| | |
|---|---|
| Automated tests | **1100 pass** against real Postgres, the stand-in Redis and the ClickHouse engine; 1 known failure needs real Redis pub/sub |
| End-to-end (server) | **22/22** against the full Docker stack: resilience, limits, traces, cache with the real embedding model, guardrails, MCP server |
| Static checks | ruff + `mypy --strict` clean; UI typecheck, lint and build clean |
| Live check | **84/84** with every service running: grader contract on two replicas, prompts, evals, agent, dashboard, UI, shadow, load; no PII in any log |
| Eval (mock providers) | `refund-decision` v2 100% vs v1 60%, on both models; Haiku costs about a third of gpt-4.1-mini |
| Load (server) | p95 overhead 35 ms at 50 non-stop streams, 209 req/s, no errors, no lost traces (target: under 50 ms) |

> "These numbers come from mock providers and one laptop. I'll show you which ones those are, and what it takes to get the real ones."

## 6. Trade-offs and what was cut (3 min)

**Decisions, each with its reason:**
- **Python + FastAPI** (ADR-0001): one language across gateway, workers and evals; the hot path is I/O-bound.
- **Two Redis instances** (ADR-0002): state is never evicted; the cache can be.
- **Vectors in Redis, not pgvector** (ADR-0003): keeps Postgres off the hot path.
- **Breaker and budgets in Redis Lua** (ADR-0004, ADR-0005): atomic across replicas, with no coordinator.
- **PII placeholders never restored** (ADR-0007): "repeat my phone number" returns `[PHONE_1]`; safety over convenience.
- **Streamed JSON is checked before it is sent:** the client waits for a valid answer instead of receiving a broken one in pieces.

**Cut for time** (with what happens instead, [FINAL_DAY_PLAN §6](FINAL_DAY_PLAN.md)):
- admin users and roles (one admin token);
- the outbox relay (publish after commit plus a repair command);
- the judge and embedding eval scorers;
- Grafana;
- a prompt diff view;
- A/B routing, the Postman collection.

**Bonus, live:** a read-only MCP server, so an AI app can answer "which team spent the most yesterday?".

**Needs real infrastructure** ([OPEN_QUESTIONS](OPEN_QUESTIONS.md) items 8–12):
- real provider keys;
- Redis 8 (pub/sub, real latency);
- the security scans.

> "Nothing here is hidden behind a demo: each gap has a written plan and the command to close it."

## 7. What breaks at 10x, and what I'd do next (2 min)

1. Run the security scans and the chaos suite against the live URL.
2. Real keys: the real eval report, agent runs, one live cross-provider fallback.
3. Repeat the load test with real providers and on a server of its own.
4. Blocked topics judged by a small LLM: embeddings were measured and refused normal questions (M5b).
5. Then: Redis Cluster by team and provider key pooling, the two things that break first at 10x.

## Questions (remaining time)

Use the "If asked" table at the end of [DEMO_SCRIPT.md](DEMO_SCRIPT.md).
