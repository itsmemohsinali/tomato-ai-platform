# Demo script (10 minutes)

A click-by-click demo of the platform for the presentation. Each step says what to click, what the audience should see, and one sentence to say. Times are cumulative.

The order follows FINAL_DAY_PLAN §5: dashboard → prompt v1/v2 → eval report → promote → agent conversation with a forced fallback → its session view → guardrails → load numbers → shadow report.

---

## Before the demo (15 minutes, the day before and again 30 minutes before)

**Where it runs:**
- **Deployed stack** (OPEN_QUESTIONS item 12): `docker compose --env-file .env -f infra/docker-compose.yml --profile agent --profile shadow up -d`.
- **Local, mock providers:** the stack with the D7 launcher (FINAL_DAY_PLAN §3). It needs chDB downloaded again (OPEN_QUESTIONS item 10). Every screen then says **"Mock providers"**. Say so once at the start, and don't present mock numbers as model quality.

**Data to prepare** (all through the admin API or the Admin UI, and all of it **before** the teams' first gateway request, so the demo does not depend on config push):
1. Internal teams: `tomato-control create-team --name refund-agent` and `--name platform-shadow`. Put their keys in `TOMATO_AGENT_API_KEY` and `TOMATO_SHADOW_API_KEY`.
2. Refund agent team:
   - route `refund-agent` (`{"strategy": "cheapest"}`);
   - prompt `refund-agent`, v1 from `infra/seed/agent/refund-agent.v1.json`, labelled `production`;
   - `tomato-refund-agent seed`.
3. A **Support** team:
   - prompt `refund-decision` with v1 and v2 from `infra/seed/evals/`, `production` → v1;
   - dataset `refund-cases` (`infra/seed/evals/refund-cases.jsonl`, 30 items);
   - route `default` with `"shadow": {"deployment": "anthropic/claude-haiku-5-5", "sample_rate": 0.2}`;
   - blocked topic `crypto trading`.
4. **Traffic for the dashboard** (from a second terminal, 2 minutes):
   - 200–300 requests from the Support key with varied questions;
   - a few chaos requests (`X-Tomato-Chaos: fail-provider=openai`);
   - 5 refund-agent chats.
   This fills the dashboard, the trace list and the shadow report.
5. **Start one eval run** (v1, v2 × `openai/gpt-4.1-mini`, `anthropic/claude-haiku-5-5`, scorer `json_fields_match` on `decision`, `amount_inr`). Let it finish **before** the demo: 120 calls. Do not promote yet.
6. Have open:
   - one browser tab signed in to the Admin UI;
   - one terminal with `$KEY` (the Support key) and `$GW` (the gateway URL) set.
   Keep the curl commands of steps 6 and 7 ready in a text file.

**Rehearse once.** If a step fails during the demo, skip it and say what it would show. Every step stands on its own.

---

## 0:00 — The problem (30 s, no clicks)

> "Forty teams call five providers directly: the bill is unpredictable, one outage took support down for three hours, nobody knows which prompt is live, and phone numbers leak into logs. This is one gateway every team calls with the normal OpenAI SDK. I'll show it working from the admin side, then from the caller's side."

## 0:30 — Dashboard (1 min)

1. Open **Dashboard** (`/`). The default time window is 24 hours (`?hours=24`).
2. Point at the cards in order:
   - **Requests**;
   - **Error rate**;
   - **p50 latency** and **p95 latency**;
   - **Spend** with cache savings;
   - cache hit and fallback rates.
3. Scroll to **Spend by team (₹)** and **Requests and errors per hour**.

> "Every request leaves a trace event on a Redis stream after the user has their answer. A worker batches them into ClickHouse, and these figures come from per-minute rollups, so a 30-day view stays fast. Spend is in integer micro-rupees everywhere: no floating-point money."

## 1:30 — Prompt registry: v1 and v2 (1 min)

1. **Prompts** → team **Support** → **refund-decision**.
2. Show **Versions side by side** (v1 and v2) and **Labels**: `production → v1`.

> "A version never changes: the database refuses updates. A label points at a version. Callers send `X-Tomato-Prompt: refund-decision` and variables; the gateway renders the template before redaction and caching. So which version is live is a fact in one place, not something buried in code."

## 2:30 — Eval report (1 min 30 s)

1. **Evals** → the finished run → **Comparison**.
2. Show the chart **Accuracy (%) with 95% interval**, **Latency (ms)** and **Cost per item (₹)** for the 4 variants.
3. Scroll to **Items** and open one case where v1 and v2 differ.

> "Each eval call went through the gateway like any other call: traced, costed and pinned to one model, with the cache off. Accuracy has a 95% interval, because 30 cases is a small sample. On mock providers v2 wins because the mock follows the refund rules. With real keys this same report compares real models."

## 4:00 — Promote without a deploy (30 s)

1. On the report, click **Promote v2 to production**.
2. Open **Prompts → refund-decision**: `production → v2`.
3. Open **Audit log**: the newest row is `prompt.label.set`, from v1 to v2.

> "One row moves in Postgres; the new team config goes to Redis and is pushed to every gateway replica. The next request uses v2, with no deploy. Rollback is the same click back, and both are in the audit log."

*(Locally, with the stand-in Redis, the push between running processes does not work: OPEN_QUESTIONS item 9. Say it if asked.)*

## 4:30 — Refund agent with a forced fallback (1 min 30 s)

1. **Agent chat** → **Demo customer** `CUST-01` → **Start conversation**.
2. Type: *My order TMT-2001 came very late. Please refund ₹200.* The reply confirms the refund; the tool steps show `get_order → check_refund_eligibility → issue_refund`.
3. Type in a new conversation: *Everything in TMT-2003 was the wrong dish!* The badge **escalated to a person** appears, because it is over ₹1,000.
4. **The forced fallback:** make the cheapest provider fail, then ask again.
   - With mock providers, from the terminal:
     ```bash
     curl -X POST $MOCK/_program -d '{"provider": "anthropic", "mode": "status", "value": 503, "times": 100}'
     ```
   - Start a conversation as `CUST-02`: *TMT-2006 was missing the dosa, refund ₹140.* It is still refunded.
   - Then `curl -X DELETE $MOCK/_program`.

> "The money rules live in the tool code, not the prompt: 48-hour window, never more than the order total, above ₹1,000 only through a person. The model can ask for anything; the code decides. Here the cheapest provider is down and the customer doesn't notice."

*(With real providers there is no mock to program. The agent does not send the chaos header, so show the fallback with the curl in step 7b instead.)*

## 6:00 — Its session view (45 s)

1. In the last conversation, click **Session view**.
2. Show the calls in order, each with **Served by**, tokens, ₹ and latency.
3. Open the first call (**View trace**): under **Provider attempts**, Anthropic failed with 503, then OpenAI answered; the call has the **fallback** badge.

> "One conversation, every LLM call, in order: who answered, what it cost, how long it took. The failed attempt is in the trace, not hidden."

## 6:45 — Guardrails, from the caller's side (1 min 30 s)

Terminal, the normal OpenAI-compatible endpoint:

a. **PII never reaches the provider** (mock providers: `[mock:echo]` repeats what the provider received):
```bash
curl -s $GW/v1/chat/completions -H "Authorization: Bearer $KEY" \
  -d '{"model": "auto", "messages": [{"role": "user", "content": "[mock:echo] repeat my phone 9876543210 and email asha@example.com"}]}'
```
The answer says `[PHONE_1]` and `[EMAIL_1]`. With real models, ask "repeat my phone number" and the model only ever saw the placeholder.

b. **Chaos header** (the graders' hook): add `-H "X-Tomato-Chaos: fail-provider=openai"`. Still 200; `X-Tomato-Provider` names another provider.

c. **Blocked topic:** *"Any tips on crypto trading?"* → `400 blocked_topic`, before any provider call or cost.

d. **JSON repair:** the same call with `response_format` (json_schema) and `[mock:json-bad-once]` → `X-Tomato-Schema: repaired`. One repair call; both calls are billed, and the returned usage is their sum.

> "Redaction happens before the cache key, the provider, the trace and the logs, and placeholders are never turned back. Our live check scanned every service log for the test phone, email, Aadhaar and PAN: none found."

## 8:15 — Load numbers (45 s)

Open the README section **Load test: gateway overhead**.

> "The gateway measures its own overhead: time to first byte minus time spent waiting on providers. On this server, 50 clients that never pause see p95 35 ms, under the 50 ms target, at about 209 requests a second with no errors. The load test also found two real faults, a slow connection pool and lost traces, and both are fixed. One command, `infra/loadtest.sh`, repeats it."

## 9:00 — Shadow report (45 s)

1. **Shadow traffic** → team Support, route `default → anthropic/claude-haiku-5-5`.
2. Show **Pairs**, **Agreement**, **Δ p50 latency**, **Δ p95 latency**, **Δ cost**, then **Latest sample pairs**.

> "A sampled copy of real, already-redacted traffic is replayed on a candidate model after the user's answer is sent, billed to a platform team. Before switching a route to a cheaper model, we see how often it agrees, how much faster and how much cheaper it is."

## Optional — MCP server (1 min, only if it is running on the live server)

In an AI app connected to `/mcp` ([guide](GUIDE.md#mcp-server-ask-from-an-ai-app)):

1. *"Which team spent the most yesterday?"* If yesterday has no requests, the answer names the last day that has some; ask for that day.
2. *"How much of its budget is left?"*
3. *"Show its slowest request and what happened."* Open the same request under **Traces**: the figures match.

> "The AI app only picks a tool. The figures come from fixed, read-only queries, so it cannot invent a query or change anything."

## 9:45 — Close (15 s)

> "Everything you saw is tested: 1082 automated tests against real Postgres, 19 end-to-end tests on this server, and a live check of 84 points across all services. What still needs real infrastructure is written down, with the exact steps, in the open questions."

---

## If asked

| Question | Short answer | Where |
|---|---|---|
| Where does the hot path end? | At the last byte (`[DONE]`); everything after runs in the background | GUIDE "Walkthrough answers", architecture §4.2 |
| How does the circuit breaker open and close? | Redis, shared by replicas; 50% of ≥ 10 calls or 5 in a row; TTL key → half-open; 3 probes close it | architecture §5.5 |
| How do you stop the cache serving a wrong answer? | Per team and conversation; a reworded question needs the same telling words in the same order and a similar embedding. Similarity alone scores "Monday to Friday" / "Friday to Monday" 0.9996 | architecture §5.8 |
| What breaks first at 10x? | Provider quotas, then the single Redis-state node | architecture §8 |
| Why not pgvector? | Vectors in the cache Redis, next to the exact cache | ADR-0003 |
| Why are budgets in Redis? | Reserve before the call, settle after, atomically in Lua | ADR-0005 |
