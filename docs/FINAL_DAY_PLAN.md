# Final-day plan: everything left that can be built and tested on this machine

**Date:** 2026-12-25 · **Time available:** one day, for building, testing and the presentation.

**Scope:** M6, M7, M8, G1, G2, G3, then delivery and the presentation. Each part is built and tested here, with mock providers and local stores. Anything that needs a real LLM, a real Redis 8, a ClickHouse server, the embedding server or a Docker host is listed in [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 8–12. Those items say exactly what to run once that piece exists.

**Rules carried over:**
- Read `docs/` before building (`CLAUDE.md`).
- The hot path touches only Redis, TEI and providers.
- Store-native mechanisms only: no Python polling or sweeper loops.
- Money is integer micro-INR.
- Every business rule has a test against real stores.
- Commits follow coding guidelines §23 (Odoo style: `[TAG][PART] component: description` and a plain "Before/After this commit" body), with no AI attribution. Nothing is committed without the user's go-ahead.
- Any tool downloaded for testing (chDB) is deleted completely afterwards.

---

## 1. What this machine can and cannot do

| Available here | Not available here |
|---|---|
| Postgres 18 (port 5433, scratch data dir) | Docker, WSL |
| Stand-in Redis (fakeredis, port 6390). It supports strings, hashes, Lua scripts and streams with consumer groups. | Pub/sub between processes, vector search, realistic Redis latency |
| ClickHouse **engine** as embedded chDB: in-process only, downloaded for tests and deleted after | A ClickHouse **server** that several processes can share |
| Node 24 + npm (for the Admin UI) | k6, pnpm |
| Mock providers (`services/mock_provider`) | Real provider keys |
| Python 3.13, uv, the project venv | The TEI embedding server |

What that means for testing:
- **Postgres and Redis streams:** every rule is tested against the real Postgres and the stand-in Redis, the same way as in M1–M5.
- **ClickHouse queries:** tested on chDB, using the plugin from M3–M5 (rebuilt in scratch, deleted after).
- **Live demo:** needs one process that holds chDB (§3 D7), or a real ClickHouse server (OPEN_QUESTIONS item 10).

---

## 2. Priority, points and cut lines

| Order | Part | Points | What "done" means today | Cut line |
|---|---|---|---|---|
| 1 | **M6a Prompt registry** | 12 (with M6b) | Versioned prompts with variables, labels, promote/rollback without a deploy, audit log; the gateway renders `X-Tomato-Prompt` | **Must** |
| 2 | **M6b Evals** | (above) | Datasets, runs v1 vs v2 × 2 models, worker through the gateway, report (accuracy + CI, p50/p95, ₹), promote winner | **Must** |
| 3 | **M8 Refund agent** | 8 | Orders DB, tools with rules in code, loop through the gateway, session id on every call | **Must** |
| 4 | **M7 Observability** | 10 | Dashboard API (p50/p95, error rate, spend by team), trace list/detail, session view | **Must** |
| 5 | **G1 Admin UI** | Engineering + bonus | Login, dashboard, prompts/evals, traces/sessions, teams/keys/budgets/policies, agent chat | **Should**: the presentation needs it |
| 6 | **G2 Load test** | part of Engineering (10) | Gateway overhead metric, 50-stream load script, numbers in the README | **Should** |
| 7 | **G3 Shadow traffic** | bonus | Route shadow policy, sampling, shadow worker, comparison report | **Could** |
| 8 | **Delivery** | — | README, demo script, presentation outline, final checks, cleanup | **Must**, kept for the last block |

If time runs short, stop at the end of a row, not in the middle. Each row is usable on its own.

### Timeline (about 15 hours of building at full speed; the cut lines decide the rest)

| Block | Hours | Work | Gate before moving on |
|---|---|---|---|
| A | 0:00–0:30 | Step 0: shared groundwork (§3) | Lint + suite green |
| B | 0:30–3:00 | M6a registry | Registry tests green; promote applied in-process |
| C | 3:00–5:30 | M6b evals | Run 2×2 on mocks; report numbers match hand-computed ones |
| D | 5:30–7:30 | M8 agent | Scripted conversation: refund, deny and escalate paths |
| E | 7:30–8:30 | M7 dashboard API | Queries checked on chDB |
| F | 8:30–11:30 | G1 Admin UI | `next build`, typecheck and lint pass; live click-through |
| G | 11:30–12:30 | G2 load test | Table in the README |
| H | 12:30–14:00 | G3 shadow | Report on chDB |
| I | 14:00–15:30 | Delivery and presentation | Full suite, live check, cleanup, docs |

---

## 3. Shared groundwork (Step 0) and cross-cutting decisions

| # | Decision | Why |
|---|---|---|
| D1 | **Numbering.** Alembic `0006_prompts_audit`, `0007_evals`, `0008_route_shadow`. ClickHouse `004_prompts_sessions.sql`, `005_shadow.sql`. M4b moves to `0009` and `006` (update M4_PLAN.md). | Migrations are linear; whatever lands first takes the next number (M5 D21). |
| D2 | **Admin API auth (today's version):** one admin token (`TOMATO_ADMIN_TOKEN`, a secret setting, compared in constant time) on every `/api/v1/*` route. Without the token set, the admin API is off (404). Each audit row records the actor `admin`. | Users, logins, refresh cookies and roles (architecture §5.6) do not fit in one day. One token is safe if it is never sent to the browser (G1 D2). Listed in §6 as cut for time. |
| D3 | **Audit log:** table `audit_log` (id, ts, actor, action, target_type, target_id, details JSONB). Every admin write inserts its row **in the same transaction** as the change. `GET /api/v1/audit`. | Plan §3.6 "audit entries written". The same transaction means no change without a record. |
| D4 | **Internal teams:** a new CLI command `tomato-control create-team --name X [--rpm] [--budget-inr]` prints the key once. It is used for `platform-evals`, `platform-shadow` and `refund-agent`. Their keys go into the worker and agent settings. | Eval, shadow and agent traffic is billed and traced like any team (architecture §5.11, §5.15). Today only the test hook can create a team. |
| D5 | **Session id:** the gateway accepts `X-Tomato-Session-Id` (1–64 characters, `[A-Za-z0-9_-]`; anything else → 400 `invalid_request`, `param` names the header). It goes into the trace as `session_id`. | M8's session view and M6's per-run grouping both need it. |
| D6 | **Stream consumer shared:** `StreamConsumer` moves from `tomato_workers.streams` to `tomato_common.streams`. The trace worker, the eval worker (control-plane package) and the shadow worker all use it. | One tested at-least-once consumer: claim, dead-letter, acknowledge after work. No copy. |
| D7 | **Local live demo with ClickHouse:** a scratch launcher (`scratchpad/live/demo_stack.py`, never committed) runs the control plane app **and** the trace and shadow workers in one process, sharing one chDB client. The control plane takes its ClickHouse client from a factory, so the launcher can pass chDB in. | chDB allows one process per data folder. This is the only way to show the dashboard live here; production uses the ClickHouse server (OPEN_QUESTIONS item 10). |
| D8 | **Mock provider "brains"** (still never in a production image): a deterministic refund-decision mode and a scripted tool-calling mode (M6b D9, M8 D6). Every report or screen made on mocks says **"mock providers"** on it. | Exercises the whole pipeline here. Mock numbers say nothing about real prompts or models (OPEN_QUESTIONS item 8). |

**Step 0 tests:**
- `create-team` prints a working key; the name must be unique.
- A bad session id gives 400.
- `session_id` reaches the trace and ClickHouse.
- The trace worker still passes on chDB after the `StreamConsumer` move.

---

## 4. The parts

### 4.1 M6a — Prompt registry

**Done when (here):**
- A team can create a prompt and add versions. A saved version can never change.
- Version numbers stay correct under concurrent creation.
- A request with `X-Tomato-Prompt: refund-agent@production` and `tomato_variables` is rendered by the gateway.
- Wrong variables are refused with a 400.
- Promoting or rolling back a label changes what the next request uses, with no restart, and writes audit rows.

| # | Decision | Why |
|---|---|---|
| R1 | **Tables (`0006`):**<br>• `prompts` (id, team_id, name `[a-z0-9-]{1,64}`, description, created_at; unique `(team_id, name)`).<br>• `prompt_versions` (id, prompt_id, version int, messages JSONB, variables_schema JSONB, temperature nullable, content_hash, created_at; unique `(prompt_id, version)`).<br>• `prompt_labels` (prompt_id, label `[a-z0-9-]{1,32}`, version, updated_at; PK `(prompt_id, label)`; a composite foreign key `(prompt_id, version)` so a label can only point at a version of its own prompt).<br>• `audit_log` (D3). | Architecture §5.10. |
| R2 | **Immutability in the database:** a `BEFORE UPDATE` trigger on `prompt_versions` raises an error. The service has no update path. | Plan §3.6 "update attempt rejected". The database enforces it, so no code path can get around it. |
| R3 | **Version numbers:** the prompt row is locked (`SELECT … FOR UPDATE`), then `max(version)+1`; the unique constraint is the backstop. At most 100 versions per prompt and 32 KB per version. | Monotonic under concurrent creation (§3.6), with no gaps from failed inserts. The caps keep the projection small. |
| R4 | **Template:** a version holds chat `messages` whose `content` may contain `{{name}}`, plus a JSON schema for the variables. On save:<br>• every placeholder must be a property of the schema;<br>• the schema gets `additionalProperties: false` and all placeholders as `required`;<br>• the schema is checked with `check_schema`. | Missing, extra and wrong-type variables are then all one schema check (400 `prompt_variables_invalid`, listing the errors). |
| R5 | **Rendering:** one `re.sub` pass over the **template**, with a function that inserts each value (strings as-is, others as JSON). Values are never scanned again, so `{{` inside a value stays literal. The rendered messages go **before** the caller's own `messages`. With a prompt header, `messages` may be empty. The version's `temperature` applies only if the caller set none. | §3.6 "no template injection". Prepending keeps the caller's turns as the conversation. |
| R6 | **Projection:** `TeamConfig.prompts: dict[name, PromptConfig]`, where `PromptConfig` has `versions: dict[int, PromptVersionConfig]` and `labels: dict[str, int]`. All versions are projected (evals call `name@v2`), within the R3 caps. Promote = update the label row + audit row + bump the team version, then republish through the existing team-config path. | Reuses the M1 config push: no new key, no new channel. The gateway stays memory-only. |
| R7 | **Gateway:**<br>• `X-Tomato-Prompt` takes `name`, `name@label` or `name@v3`; a bare `name` means `production`.<br>• Unknown prompt, label or version → 400 `prompt_not_found` (`param`: the header).<br>• Rendering happens **before** the guardrails, so variable values are redacted too, and before the cache key, so a promote changes the key by itself.<br>• The trace gains `prompt_name`, `prompt_version`, `prompt_label`. | Architecture §5.10 and §5.8 ("promoting a prompt version invalidates the cache naturally"). |
| R8 | **Admin API** (all writes audited):<br>• `POST /api/v1/teams/{id}/prompts`<br>• `POST /api/v1/prompts/{id}/versions`<br>• `GET /api/v1/teams/{id}/prompts`<br>• `GET /api/v1/prompts/{id}` (versions + labels)<br>• `PUT /api/v1/prompts/{id}/labels/{label}` `{version}` (promote and rollback)<br>• `GET /api/v1/audit?limit&before` | The UI and the scripts use the same API. Paths follow the guidelines' versioned REST rule (`/api/v1`). |

**Tests (real Postgres, stand-in Redis):**
- The update trigger rejects a change.
- 10 concurrent version creations give versions 1..10.
- Placeholder/schema mismatches are refused at save time.
- Missing, extra and wrong-type variables each give 400.
- `{{x}}` inside a value stays literal.
- `name@v2`, `name@production` and a bare `name` all resolve; unknown → 400.
- PII inside a variable reaches the provider as a placeholder.
- Promote bumps the version, republishes and writes an audit row.
- A gateway with the old config serves v1; once the published update is applied (in-process `_apply_message`, as the M1 tests do), it serves v2.
- Rollback restores v1.
- The trace carries the prompt fields; ClickHouse `004` is checked on chDB.

**Needs real infrastructure:** proving "every running gateway switches within 1 s" needs pub/sub between processes (OPEN_QUESTIONS item 9).

**Build result (M6a):**
- Built as above, plus: identical content to the latest version → 409 `prompt_version_unchanged` (sha256 of the canonical JSON); at most 50 prompts per team; a declared variable no message uses is refused; `X-Tomato-Session-Id` (D5) is checked and traced; CLI `create-team` (D4) prints the team id, key id and key once.
- JSON-schema helpers moved to `tomato_common.json_schema` (gateway M5a checks and the prompt registry share them); template helpers in `tomato_common.prompts`.
- Every admin error uses one envelope `{"error": {code, message, param}}`: 401 token, 404 team/prompt/version, 409 duplicate, 422 invalid.
- Tests: 30 control-plane and gateway tests for the list above, plus 5 shared unit tests. The concurrency test was checked by removing the row lock: it failed with a duplicate version, as it should.
- Full suite 621 passed, 10 skipped (need ClickHouse/Docker), 1 known failure (pub/sub on the stand-in Redis). Lint and mypy clean.
- Live (Postgres + stand-in Redis + mock providers): 12/12 checks. The running gateway did not see the promote (no pub/sub between processes on the stand-in, item 9); a second gateway started afterwards served v2 from the published config.
- `004_prompts_sessions.sql` was checked on chDB with M7 (§4.4).

### 4.2 M6b — Eval datasets and runs

**Done when (here):**
- A JSONL dataset is imported in one batch.
- A run of prompt v1 vs v2 × 2 deployments goes through the gateway, from a worker that resumes after a crash without duplicates.
- One query gives, per variant: accuracy with a 95% interval, p50/p95 latency, total and per-item ₹, and error rate.
- The winner can be promoted.

| # | Decision | Why |
|---|---|---|
| E1 | **Tables (`0007`):**<br>• `datasets` (id, team_id, name, created_at; unique `(team_id, name)`).<br>• `dataset_items` (id, dataset_id, variables JSONB, expected JSONB, tags text[]).<br>• `eval_runs` (id, team_id, dataset_id, prompt_id, scorer JSONB, status `queued|running|done|failed`, expected_results int, created_at, finished_at).<br>• `eval_variants` (id, run_id, prompt_version, deployment_id).<br>• `eval_results` (run_id, item_id, variant_id, output text, score real, latency_ms, prompt_tokens, completion_tokens, cost_micro_inr bigint, error text, trace_id, created_at; **unique `(run_id, item_id, variant_id)`**). | Architecture §5.11; plan §3.6 "unique per (run, item, variant)". |
| E2 | **Import:** `POST /api/v1/datasets` with JSONL lines `{"variables": {…}, "expected": …, "tags": […]}`. Every line is validated first; then **one** multi-row INSERT. At most 5,000 items; the first bad line → 400 with its line number. | Batching (guidelines). One bad line does not leave half a dataset. |
| E3 | **Run creation:** `POST /api/v1/eval-runs` `{dataset_id, prompt_id, versions: [1, 2], deployments: [id, id], scorer}`. Run and variants (versions × deployments) are written in one transaction. Then one pipelined `XADD` per (item, variant) to `stream:eval`. If Redis fails, the run stays `queued`, and `POST /api/v1/eval-runs/{id}/resume` enqueues only the pairs with no result. | Postgres is the truth; the stream only carries work. Resume covers a lost enqueue and a crashed worker. (A full outbox is cut for time, §6.) |
| E4 | **Eval worker:** `tomato-control eval-worker`, in the control-plane package (it owns the tables), on the shared `StreamConsumer` (D6). Consumer group `eval-workers`; at most 8 calls at once (semaphore). Per job, it calls the **gateway** with the `platform-evals` key:<br>• headers: `X-Tomato-Prompt: <name>@v<N>`, `X-Tomato-Cache-Control: no-cache`, `X-Tomato-Session-Id: eval-<run>`;<br>• body: `model` = the deployment's model id, `tomato_variables` = the item's variables.<br>It measures latency and computes cost from the returned usage × the deployment's prices (read once per run). It scores, then `INSERT … ON CONFLICT DO NOTHING`. In the **same transaction**, it marks the run `done` when the result count reaches `expected_results`. | Same code path as users: every eval call is traced, costed and guarded (architecture §5.11). Redelivery after a crash cannot duplicate (unique key). No polling loop marks runs done. |
| E5 | **Scorers built today:** `exact_match` (case and space normalised), `json_fields_match` (listed fields equal; numbers within a tolerance), `regex`, `numeric_tolerance`. Scores are 0 or 1. A failed call scores 0 and counts in the error rate. | All deterministic and testable here. `llm_judge` and `embedding_similarity` need a real LLM or TEI (OPEN_QUESTIONS items 8 and 11). |
| E6 | **Report — one query:** `GROUP BY variant_id` over `eval_results`: count, `avg(score)`, `percentile_cont(0.5/0.95)` of latency, sum and avg of cost, errors. **95% interval: Wilson score interval**, computed from n and the passes. | Plan: "aggregated by one query". With 0/1 scores, Wilson is exact enough and needs no resampling. The plan's bootstrap gives the same answer for binary scores at far more cost (deviation, noted). |
| E7 | **Per-item view:** `GET /api/v1/eval-runs/{id}/items?limit&after`: each item with every variant's output and score, side by side, paged. | Lets a person see *why* v2 wins. |
| E8 | **Promote winner:** the UI's button calls the R8 label endpoint with the winning version (audited). | Architecture §5.11 feedback loop. Updating `quality_score` for routing is cut for time (§6). |
| E9 | **The demo prompt and dataset:**<br>• Prompt `refund-decision`: v1 has a short policy; v2 adds the 48-hour window and the ₹1,000 escalation rule. Both ask for JSON `{"decision": "approve|deny|escalate", "amount_inr": n}` through `response_format` json_schema, which also exercises M5 validation and repair.<br>• Dataset `refund-cases`: 30 cases built from the M8 seed orders (late delivery, missing item, already refunded, window expired, high value, partial).<br>• Scorer: `json_fields_match` on `decision` and `amount_inr`. | One dataset serves M6 and M8 (architecture §5.18). On mocks, the refund brain (M8 D6) applies only the rules written in the rendered system prompt, so v2 scores higher **because of its text**. The report is labelled "mock providers". |

**Tests:**
- Import a valid file, then a file whose 3rd line is bad (400 naming line 3, nothing stored).
- A run on mocks; the report numbers match ones computed by hand from the stored results.
- A job delivered twice gives one result.
- Kill the worker mid-run, resume: no duplicates, and the run ends `done`.
- The run becomes `done` exactly once.
- Each scorer, including edge cases (missing field, number tolerance).
- The Wilson interval at 0/n and n/n.
- Calls really go through the gateway: traces with `session_id eval-<run>` and the prompt fields.
- Promote winner writes an audit row.

**Needs real infrastructure:** a meaningful v1 vs v2 accuracy report needs two real models (OPEN_QUESTIONS item 8).

**Build result (M6b):**
- Built as above, with these changes, each found while building:
  - **Whose key (changes D4 and E4).** The gateway resolves `X-Tomato-Prompt` from the calling team's own prompts, which is right: no team may use another's. A `platform-evals` key could therefore never call the team's prompt under test. Instead, the worker signs a short-lived key (15 min, in memory only, never stored) for the team that owns the run, with key id `eval-<run id>`. Eval calls are billed to that team's budget and limits (an eval is that team's spend), and traces show the key id. `create-team` (D4) stays for M8 and G3.
  - **The answer format lives on the prompt version.** E9 needs both versions to ask for JSON, so a version now carries an optional `response_format` (migration `0007`, part of the content hash, checked at save time). The gateway applies it when the caller sets none, and checks and repairs the answer as in M5a. Architecture §5.10 already listed an "optional output schema".
  - **Run status `queued → running → done`; `failed` dropped.** Nothing would set it: a job that keeps failing goes to `stream:eval:dlq`, and `resume` re-queues it.
  - **A bad dataset line gives 422 `invalid_dataset`** ("Line 3: …"), the admin API's one status for invalid input (guidelines), not 400.
  - **A run is refused up front** if any item's variables do not fit a chosen version's schema, instead of 4 × N failing calls.
- The worker answers only "gateway busy" (429 `rate_limit_exceeded`, 503 not ready / state store down, connection refused) by retrying in place. Any other failure leaves the batch pending for redelivery. An answer served by another model than the variant's is stored as an error, so it never counts.
- Endpoints: `POST /api/v1/teams/{id}/datasets?name=` (JSONL body), `GET /api/v1/teams/{id}/datasets`, `POST /api/v1/eval-runs`, `GET /api/v1/teams/{id}/eval-runs`, `GET /api/v1/eval-runs/{id}` (report), `GET /api/v1/eval-runs/{id}/items?limit&after`, `POST /api/v1/eval-runs/{id}/resume`. CLI `tomato-control eval-worker`; Compose service `eval-worker`.
- D6 done: `StreamConsumer` now lives in `tomato_common.streams`, with its tests.
- Seed: `infra/seed/evals/` (two prompt versions, 30 cases, scorer). Mock refund brain in `tomato_mock_provider/refund_brain.py` (the E9 half of A6; the tool-calling half comes with M8).
- Tests: 37 new (scorers, Wilson edges, import, refusals, a full 120-job run with the report checked against numbers computed from the stored rows, a job delivered twice, worker death then resume, four racing workers, a busy gateway, a wrong model, a lost enqueue, the answer format in gateway and registry, the refund brain). Two checks done by breaking the code on purpose: without the run-row lock the race test failed 3 of 3 times; without the "already answered" skip the duplicate test saw 31 calls.
- Full suite 658 passed, 10 skipped (ClickHouse/Docker), 1 known failure (pub/sub on the stand-in Redis). Lint and mypy clean.
- Live (real gateway, mock providers, worker in its own process): 13/13 checks. Report: v1 0.60 (95% 0.42–0.75), v2 1.00 (0.89–1.00) on both models; 120 gateway traces with session `eval-<run>`; winner promoted and audited.

### 4.3 M8 — Refund agent

**Done when (here):**
- A customer chats; the agent looks up orders, checks eligibility and refunds, denies or escalates.
- Refund rules are enforced in code, whatever the model asks.
- Every LLM call goes through the gateway with the session id, and every turn returns its trace ids.

| # | Decision | Why |
|---|---|---|
| A1 | **Service:** `apps/refund_agent` (package `tomato_refund_agent`, uv workspace member, FastAPI). Its own database `orders` with its own Alembic history, plus `tomato-refund-agent seed`, which is idempotent and loads about 20 customers and 60 orders (₹ amounts, Indian cities and restaurants) with the tricky cases from architecture §5.18. | Architecture §5.18: a separate app that uses the platform like any team would. |
| A2 | **Tools** (OpenAI tool format):<br>• `get_customer_orders(limit)`<br>• `get_order(order_id)`<br>• `check_refund_eligibility(order_id, reason)`<br>• `issue_refund(order_id, amount_inr, reason, idempotency_key)`<br>• `escalate_to_human(order_id, summary)`<br>**Rules in code:**<br>• refund window ≤ 48 h after delivery;<br>• no second refund beyond the order total;<br>• valid reason category;<br>• above ₹1,000 → must escalate.<br>`issue_refund` re-checks eligibility, and its `idempotency_key` is unique in the database. | The model can be wrong or tricked; the money rules cannot (architecture §5.18). |
| A3 | **Authorization:** a session is bound to one `customer_id`. Every tool filters by it, so another customer's order is "not found". The customer id is never a tool argument. | Prompt-injection safe by design. |
| A4 | **Loop:**<br>• the OpenAI SDK with `base_url = <gateway>/v1` and the `refund-agent` team key;<br>• headers `X-Tomato-Route: refund-agent`, `X-Tomato-Prompt: refund-agent@production`, `X-Tomato-Session-Id: <session>`;<br>• temperature 0, at most 8 tool steps (then escalate);<br>• tool errors go back to the model as tool messages. | Architecture §5.18. Uses M6 prompts and M7 sessions. |
| A5 | **API:** `POST /agent/sessions` `{customer_id}` → session id; `POST /agent/sessions/{id}/messages` `{text}` → reply, tool steps, trace ids. History is kept in the `orders` database (`agent_messages`), so the service holds no state. | Any replica can serve the next turn. The UI chat page (G1) and the demo script use this API. |
| A6 | **Scripted mock tool calls** (D8): when a request carries these tools, the mock decides by rule:<br>• no tool result yet → `get_order` with the order id from the user text;<br>• after `get_order` → `check_refund_eligibility`;<br>• eligible → `issue_refund`; above ₹1,000 → `escalate_to_human`; not eligible → a final refusal;<br>• after a refund or escalation → a final text.<br>The same rule engine answers `refund-decision` (E9). | Tests the loop, tools, rules, gateway and traces end to end without a real model. Real model behaviour is OPEN_QUESTIONS item 8. |

**Tests (real Postgres `orders`):**
- Each rule: window, already refunded, over the cap, partial refund.
- Idempotent refund: the same key twice → one refund.
- Another customer's order → "not found".
- The step cap leads to escalation.
- A full scripted conversation for each path: approve, deny, escalate.
- A conversation with chaos `fail-provider=…` still finishes through fallback, and its traces show the fallback.
- Every call carries the session id and prompt header.

**Build result (M8):**
- Built as above, with these changes, each found while building:
  - **Turns cannot overlap.** History rows are keyed by session, turn and position, so if two messages of one session are answered at once, the second one stored gets 409 `turn_conflict` ("send it again") instead of mixing two histories. The service still keeps no state between turns.
  - **The step cap keeps a valid history.** When the 8 steps run out, the unanswered tool calls of that last step are dropped, an escalation is recorded, and the stored turn ends with the hand-over reply, so the next turn still sends the model a well-formed conversation.
  - **An LLM failure is kept.** If the gateway call fails, the user's message and a "please try again" reply are stored, and the API answers 502 `llm_unavailable` with the trace ids so far.
  - **Errors use the platform's envelope** (`{"error": {code, message, param}}`): 404 `customer_not_found` / `session_not_found`, 409, 422 `invalid_request`, 502.
  - **Orders database:** created by `infra/postgres/init-orders.sql` on the same Postgres server (only when its volume is new). Compose services `migrate-orders`, `seed-orders` and `refund-agent`, under the `agent` profile because the agent needs its team's key in `.env`. The agent listens on `127.0.0.1:8010` only and is not behind Caddy: it is a demo with no customer sign-in.
- Rules in code (`rules.py`, applied by `check_refund_eligibility` and again inside `issue_refund`): valid reason, delivered, at most 48 h after delivery, something left to refund. `issue_refund` locks the order row, so refunds of one order run one at a time and can never pass the order total together; it also enforces the ₹1,000 escalation limit and a unique `idempotency_key` (same key and amount → `already_done`, different → error).
- Mock tool brain (A6) in `tomato_mock_provider/agent_brain.py`: works in OpenAI and Anthropic format, turned on only when a request carries the agent's tools (other tool requests keep the old behaviour). It reads the order id, reason words and any ₹ amount from the customer's message.
- Seed: `tomato-refund-agent seed` (20 customers, 61 orders, times relative to now, safe to run again; demo cases on `CUST-01` and `CUST-02`, listed in `infra/seed/agent/README.md`). Prompt `infra/seed/agent/refund-agent.v1.json` (variable `customer_name`).
- Tests (real Postgres `orders_test`): 31 new (each rule, refund cap and partial refund, idempotent refund, another customer's order, bad tool arguments, ten refunds racing on one order, escalation record, approve / deny / escalate / ask-for-order-id conversations, every call's headers and variables, step cap then a valid next turn, a repeated request paying once, two turns at once, provider failure, the HTTP API and its errors, the mock brain in both formats). Checked by breaking the code on purpose: without the order-row lock the race test failed 3 of 3 times.
- **The chaos conversation was checked live, not as an automated test:** an automated version needs the gateway and the agent running together (the compose e2e suite, which needs Docker; OPEN_QUESTIONS item 12).
- Full suite 689 passed, 10 skipped (ClickHouse/Docker), 1 known failure (pub/sub on the stand-in Redis). Lint and mypy clean.
- Live (agent as its own server → real gateway → mock providers): 16/16 checks. Approve ₹200, deny (past 48 h), escalate (₹2,440), another customer's order "not found", 404 for an unknown customer. With anthropic returning 503 on every call, the next conversation still refunded ₹140: the first call failed over to openai after two 503s, then the breaker skipped anthropic. All 17 calls have gateway traces carrying their chat's session id, route `refund-agent` and prompt `refund-agent@production`.

### 4.4 M7 — Observability

**Done when (here):**
- The control plane serves, for a time window: p50/p95 latency, error rate and ₹ spend **by team** (plus requests, tokens, cache hit rate, fallback rate), an hourly series for charts, a trace list with filters, trace detail, and a session view.
- All queries are checked on chDB.

| # | Decision | Why |
|---|---|---|
| O1 | **Source:** dashboard numbers come from the `traces_minute` rollup (`quantilesMerge` for latency, sums for the rest), so a 30-day view reads thousands of rows. Team names come from Postgres in **one** query and are joined in memory. | Architecture §5.13. No N+1. |
| O2 | **Endpoints:**<br>• `GET /api/v1/dashboard?hours=24` (per team + hourly series)<br>• `GET /api/v1/traces?team_id&route&status&before&limit` (newest first, cursor `before`)<br>• `GET /api/v1/traces/{trace_id}`<br>• `GET /api/v1/sessions/{session_id}` (calls in time order) | M7 and the M8 "view trace" link. |
| O3 | **ClickHouse `004_prompts_sessions.sql`:** `traces` gains `prompt_name`, `prompt_version`, `prompt_label` and `session_id`, plus bloom-filter skip indexes on `trace_id` and `session_id`. Idempotent, like `002` and `003`. | Lookup by trace or session without a full scan. |
| O4 | **ClickHouse client in the control plane:** an optional setting `clickhouse_url`; without it, the dashboard endpoints answer 503 `analytics_unavailable`. The client comes from a factory (D7). | Postgres-only operation still works; the launcher can pass chDB in. |

**Tests (chDB):**
- Rows for 3 teams with known latencies, errors and costs → the dashboard numbers equal the same aggregates computed straight from `traces FINAL`.
- Filters and the cursor.
- A session view in order.
- An unknown trace gives 404.
- 503 without ClickHouse.

**Cut for time:** Grafana dashboards and Prometheus alert rules (§6). The metrics already exist on the internal port.

**Build result (M7):**
- Built as above, with these changes, each found while building:
  - **The ClickHouse client is created on first use, not at startup.** With `TOMATO_CLICKHOUSE_URL` set but ClickHouse down, the control plane still starts; the four views answer 503 `analytics_unavailable` and work as soon as ClickHouse is reachable (tested). Without the setting they always answer 503, and everything else works.
  - **The trace list has a time window** (`hours`, default 24, at most 720) besides the cursor, so a page never scans the whole 400-day table. The cursor is `<ms>_<trace id>` of the last row (keyset on `ts, trace_id`); a forged one gives 422 `invalid_cursor`.
  - **The dashboard can be narrowed to one team** (`team_id`), for the team drill-down in the UI. Its all-teams row comes from the same query (`GROUPING SETS`), so the overall p50/p95 are merged from the same quantile states, never averaged across teams.
  - **The session view takes an optional `team_id`**, because session ids are chosen by callers and two teams can use the same one. Its totals (calls, ₹, tokens, latency) come from window functions in the same read as the calls. At most 500 calls are listed.
  - **Times are read as Unix milliseconds** and turned into UTC times in Python, so the answer does not depend on the ClickHouse server's or the driver's timezone handling.
- Endpoints (admin token, as all of `/api/v1`): `GET /api/v1/dashboard?hours&team_id` (per team: requests, 4xx, 5xx, error rate, p50/p95, ₹ spend and saved, tokens, cache hit rate, fallback rate; the same for all teams; an hourly series), `GET /api/v1/traces?hours&team_id&route&status&before&limit`, `GET /api/v1/traces/{trace_id}` (every attempt, PII counts, prompt, schema result), `GET /api/v1/sessions/{session_id}?team_id`. Team names come from Postgres in one query per response.
- The session id pattern moved to `tomato_common.traces` (the gateway checks it, the session view validates it). The ClickHouse test fixtures moved to the root `conftest.py` (workers and control plane share them). Compose gives the control plane `TOMATO_CLICKHOUSE_URL`.
- Tests: 20 new, on chDB (`clickhouse_connect`'s own chDB backend behind a scratch async wrapper, so results are decoded exactly as from a server). Events go through the real pipeline (Redis stream → trace worker → ClickHouse), then the dashboard's per-team, all-teams and hourly figures are compared with the same aggregates computed from `traces FINAL`, plus hand-computed values. Also filters, paging without gaps or repeats, trace detail, session order and totals, 404s, 422s, 401, and 503 without or with an unreachable ClickHouse. Checked by breaking the code on purpose: a wrong error count, `<=` in the cursor, and a reversed session order each failed tests.
- `004_prompts_sessions.sql` now checked on chDB (the schema test applies every file twice).
- Full suite 719 passed, 0 skipped (ClickHouse tests on chDB), 1 known failure (pub/sub on the stand-in Redis). Lint and mypy clean.
- Live (D7 launcher: control plane + trace worker sharing chDB in one process; real gateway; mock providers): 18/18 checks. 7 requests of a fresh team (5 normal, 1 with `fail-provider=anthropic`, 1 refused 400) show up in the list newest first with the team name; the dashboard shows 7 requests, 1 client error, fallback rate 1/7, and spend equal to the sum of the trace costs; the chaos trace shows `anthropic: chaos_failed → openai: succeeded`. A refund-agent chat during an anthropic outage refunded ₹60, and its session view lists the turn's 4 calls in order, the first one after two anthropic 503s, served by openai.

### 4.5 G1 — Admin UI

**Done when (here):** `next build`, the TypeScript check and ESLint pass, and a live click-through against the local stack works (D7): log in, see the dashboard, promote a prompt, run an eval and read its report, open a trace and a session, create a team and its key, change a budget/limit/topics/route, chat with the agent.

| # | Decision | Why |
|---|---|---|
| U1 | **Stack:** `apps/admin-ui`: Next.js (App Router) + TypeScript + Tailwind + Recharts, with npm. shadcn/ui, TanStack Query and pnpm are cut for time. | Tech stack §3.8, trimmed to what one day allows. |
| U2 | **Auth:**<br>• A login page takes a username and password (changed at Delivery from typing the token itself: `TOMATO_ADMIN_USERNAME` / `TOMATO_ADMIN_PASSWORD`, compared in constant time on the UI's server, which then uses its own `TOMATO_ADMIN_TOKEN`). A server route handler checks the token against `GET /api/v1/whoami` and stores it in an **httpOnly, SameSite=Strict** cookie (Secure in production).<br>• Middleware sends any page to `/login` without it.<br>• **All** control-plane and agent calls go through server-side handlers that add the token. The browser never sees the token and never calls the control plane directly, so no CORS change is needed. | The token never reaches page JavaScript (security, architecture §7). |
| U3 | **Screens, in build order:**<br>1. Dashboard: table by team + p50/p95 and spend charts.<br>2. Prompts: versions side by side, labels, promote/rollback.<br>3. Evals: datasets with JSONL upload, run form, report table + accuracy/latency/cost charts, per-item view, promote winner.<br>4. Traces: list, detail with attempts, session view.<br>5. Teams: create (key shown once), budget, RPM, blocked topics, routes JSON editor with server validation.<br>6. Keys: list, new key, revoke.<br>7. Agent chat: pick a demo customer, chat, a "view trace" link per turn.<br>8. Shadow report (G3).<br>9. Audit log. | The first four carry the presentation. |
| U4 | **Admin API needed for screens 5–6** (all audited): list teams with policies (batched, as `policies_by_team`), create team, budget set/clear, key RPM, blocked topics, route set/delete, keys list/new/revoke. **Revoke** sets `revoked_at` and writes the gateway's existing revocation key (`revoked_api_key_key`). | Reuses the M3–M5 services; revocation is already checked by the gateway. |

**Tests:**
- Control-plane admin API: the token is required (missing/wrong → 401); each write leaves its audit row; revoke makes the gateway answer `401 api_key_revoked`.
- UI: build, typecheck, lint, and a scripted live check that every page returns 200 after login and redirects without it.
- Playwright is cut for time (§6).

**Build result (G1):**
- Built as above, with these changes, each found while building:
  - **Team changes are now audited.** Budget, key limit, blocked topics, routes, team creation, new key and revoke each write their audit row in the same transaction, whether made from the UI, the API or the CLI (actor `admin`, `cli` or `test-hook`). Before G1 only prompt and eval changes were.
  - **Revoke** sets `revoked_at` (revoking twice keeps the first time) and writes the gateway's revocation marker with a TTL that ends when the key expires, so Redis removes it by itself. `tomato-control project-all` now also restores the markers of revoked keys that have not expired, after Redis data loss.
  - **A team name already taken (same short name) gives 409 `team_exists`**, using `ON CONFLICT` so two admins creating the same team at once get a clean answer. Before, the CLI failed with a database error.
  - **New key for an existing team** (`POST /api/v1/teams/{id}/keys`): rotation is "create new, switch callers, revoke old". The key is shown once.
  - **`GET /api/v1/deployments`** lists the route candidates for the routes editor and the eval run form.
  - **The UI's own server routes live under `/bff/*`, not `/api/*`**: Caddy sends `/api/*` to the control plane, so the two would have clashed.
  - **Writes are checked against the browser's Origin** (compared with the Host header, which Caddy keeps), on top of the SameSite=Strict cookie. The cookie is `Secure` when the page was served over https, so a local http run still works.
  - **Next.js 16.5:** middleware is now called "proxy" (`src/proxy.ts`); the new Cache Components mode is left off, because every admin page shows live data and must never be cached.
  - Keys get one screen together with their team (U3 items 5 and 6), since a key always belongs to one team.
- Screens: dashboard, traces (list, detail, session), prompts, evals (datasets, run form, report, items, promote winner), teams and keys, agent chat, audit log. The shadow report screen comes with G3.
- Docker: `infra/docker/admin-ui.Dockerfile` (standalone Next.js server, non-root, read-only root filesystem in compose, health check), compose service `admin-ui`, Caddy route `/`. CI gets an `admin-ui` job (format, lint, typecheck, build) and builds the image.
- Tests:
  - Control plane: 40 new tests (`test_team_api.py`) against real Postgres and the stand-in Redis: token required on every new endpoint (missing or wrong → 401), each write leaves exactly its audit row and a failed one leaves none, changes reach the projected gateway config, the revocation marker exists with the right TTL, `project-all` restores it, 404s, 409, 422s. Breaking the code on purpose (no revocation marker, a wrong audit action, duplicate teams allowed) failed tests each time.
  - UI: format check, ESLint (0 warnings), TypeScript strict, `next build`.
  - Full suite 759 passed, 0 skipped (ClickHouse tests on chDB), 1 known failure (pub/sub on the stand-in Redis). Lint and mypy clean.
  - Live (D7 launcher + gateway + eval worker + refund agent + mock providers, the UI as the same standalone server the image runs): a scripted click-through, 97/97 checks. It sends the requests the screens send, through the UI's own routes, then checks each page shows the result: redirect to `/login` when signed out; wrong token and cross-origin writes refused; httpOnly + SameSite=Strict cookie; every page 200; create a team (key shown once, only the last 4 shown after); budget, key RPM, blocked topic and route set in the UI and enforced by the gateway; new key, revoke → gateway `401 api_key_revoked`, the other key still works; prompt v1/v2, promote and roll back; dataset upload, 2 versions × 2 models run to the end (v2 100%, v1 60% on the mock), report, promote the winner; agent chat refunds ₹50, its "view trace" links and session view work; dashboard and filtered trace list show the new team; every action in the audit log; the admin token in no page; sign out.
- Not checked here: changes made in the UI reaching gateways that are **already running** need real pub/sub (OPEN_QUESTIONS item 9); locally the live check makes every change before the team's first gateway request. Playwright is cut for time (§6).

### 4.6 G2 — Load test

**Done when (here):** the gateway exports `gateway_overhead_seconds`; a script runs 50 concurrent streams; the README has a table (p50/p95/p99 overhead, throughput, errors, machine). It says plainly that these are local numbers with the stand-in Redis.

| # | Decision | Why |
|---|---|---|
| L1 | **Metric:** `gateway_overhead_seconds{stream}` = (request arrival → provider request sent) + (provider first byte → that byte written to the client). For a cache hit, it is the whole request. | "Provider time excluded" (brief): measured inside the gateway, so it does not depend on the provider. |
| L2 | **Load script:** `tools/loadtest/stream_load.py` (httpx, asyncio): 50 concurrent streaming clients for 60 s; the mock answers with a fixed 200 ms first chunk (`slow_first_chunk`). It reports client time-to-first-byte minus 200 ms as a cross-check, and reads the histogram from the metrics port. | No k6 download (deviation from tech stack §3: same measurement, one less tool). The two independent measures check each other. |

**Needs real infrastructure:** the stand-in Redis is single-threaded Python and adds latency of its own. Numbers that count for the brief need a real Redis 8 (OPEN_QUESTIONS item 9), ideally on the deployment VM (item 12).

**Build result (G2):**
- **Metric** (`services/gateway/src/tomato_gateway/overhead.py`): a small ASGI middleware around the chat endpoint takes (arrival → first response byte) and subtracts provider time. The attempt runner adds to a per-request "provider clock": every attempt's duration (failed attempts included) and every backoff wait, timed with `perf_counter`. This measures L1 without timestamps inside the stream pump, and a cache hit counts whole because no provider time is added. Only status 200 is observed; the `stream` label comes from the response type.
- **Load script** `tools/loadtest/stream_load.py`: as L2, plus a warm-up (default 5 s, not counted), a unique message per request (no cache hits), the mock reset afterwards, and `--concurrency` / `--duration-s` to sweep. Quantiles come from the histogram buckets the way Prometheus' `histogram_quantile` computes them; a quantile above the top bucket is reported as "> 1 s", not as a made-up value.
- Tests: 4 unit tests of the middleware (provider time excluded, time not reported as provider time counts, stream label, errors and other paths not observed) and 4 through the real chat endpoint (slow provider with and without streaming: the request takes > 0.3 s and the overhead stays small; slow failures + backoff before a fallback count as provider time; a request every provider fails is not observed). Leaving out each part of the provider clock on purpose (successful calls, failed calls, backoff waits) failed tests each time; the backoff is pinned in its test, since a random wait can be near zero. Full suite 767 passed (ClickHouse tests on chDB), 1 known failure (pub/sub on the stand-in Redis); lint and mypy clean.
- **First local result (replaced on 2026-12-27, see the README table): 1 stream p95 15 ms; 50 streams p95 769 ms, 49 req/s, 0 errors. The brief's p95 < 50 ms at 50 streams is not met on this machine.** The single local gateway process saturates one CPU core at about 35–50 req/s; the 50 clients (no pause between requests) ask for about 250. The waiting is inside the gateway, so it is overhead. A cProfile run under load points at httpx/httpcore's connection-pool bookkeeping (a readiness `select` per pooled connection per request), then Windows socket overhead and the stand-in Redis.
- **Not done here (needs the target machine):** the measurement that counts is Linux + uvloop/httptools (as the image runs) + real Redis 8, with enough replicas; OPEN_QUESTIONS item 9 lists the steps, including what to try if one replica is still slow.

### 4.7 G3 — Shadow traffic

**Done when (here):**
- A route with `shadow: {deployment, sample_rate}` copies sampled successful requests (already redacted) to a stream after the response.
- A worker replays them on the candidate through the gateway.
- A report per (route, candidate) shows count, Δ p50/p95 latency, Δ cost, agreement rate and sample pairs. The user's request is never slowed or changed.

| # | Decision | Why |
|---|---|---|
| S1 | **Policy (`0008`):** route columns `shadow_deployment`, `shadow_sample_rate` (0–1, CHECK); `RoutePolicy.shadow`. | Architecture §5.15. |
| S2 | **Sampling:** done in the ledger's close, in the background. Only for status 200, a provider answer (not a cache hit), not a request marked `X-Tomato-Shadow`. With `random() < rate`, `XADD stream:shadow MAXLEN ~100000` carries: the redacted request, route, team, primary deployment, latency, cost and output text. Skipped above 64 KB. | Off the hot path, bounded memory. The shadow call itself is marked, so it is never shadowed again. |
| S3 | **Worker:** `tomato-workers shadow` (shared consumer, D6). It calls the gateway with the `platform-shadow` key, the candidate model, `X-Tomato-Shadow: 1` and `no-cache`. Cost = usage × the candidate's prices from the catalog in Redis. Agreement = normalised exact match plus a token-overlap (Jaccard) score. Batched insert into ClickHouse `shadow_results` (`005_shadow.sql`, 30-day TTL). | Cost goes to the platform team, not the product team (architecture §5.15). Embedding similarity and an LLM judge need TEI and a real LLM (OPEN_QUESTIONS items 11 and 8). |
| S4 | **Report:** `GET /api/v1/shadow?route=&hours=`, one ClickHouse query per route × candidate, plus 5 sample pairs. | A UI screen (U3 item 8) and the presentation. |

**Tests:**
- Sampling at rate 0 and 1.
- Never on errors, cache hits or shadow calls.
- Redacted content only.
- The worker writes one row per message (redelivery deduplicated by message id).
- Report numbers checked on chDB.
- The primary response time is unchanged with shadowing on: the XADD happens after the response.

**Build result (G3):**
- Built as S1–S4, with these changes, each found while building:
  - **Only plain text answers are copied.** JSON-format requests are left out: their answer goes through the schema check, and a candidate's answer would need the same check to be comparable. Tool-call answers are left out too, since word agreement means nothing for them. The answer is recorded by the cache's existing recorder (shared when the cache is on), so a cut-off stream or a fallback that did not finish is never copied.
  - **Sampling is decided before the provider call**, so only a sampled request pays for recording its answer. `X-Tomato-Shadow` on a request turns sampling off (the worker's own replays).
  - **The worker replays as `platform-shadow` with the deployment id as `model`** (as the eval worker does) and checks the answer came from the candidate. A fallback answer is stored as the error `served_by_other_model`. A 4xx/5xx from the gateway is stored as an error row. An unreachable gateway or catalog is retried in place (`StoreUnavailableError`), not stored.
  - **Answers are redacted again before they are stored** (a model may write personal data the request did not hold) and cut to 4,000 characters.
  - **Report:** 2 ClickHouse queries in all (summary grouped by team, route and candidate, plus `LIMIT 5 BY` for samples), not one per route × candidate. Latency and cost compare only the pairs the candidate answered, so a failed replay neither flatters nor penalises it. The architecture's win/tie/loss needs a judge model and is not built.
- Files: `tomato_common/shadow.py` (event contract), `ShadowPolicy` on `RoutePolicy`, migration `0008_route_shadow` (two nullable columns, CHECKs: both set or neither, rate 0–1), `tomato_gateway/shadowing.py`, `tomato_workers/shadow.py`, `infra/clickhouse/005_shadow.sql` (ReplacingMergeTree keyed by stream message id, 30-day TTL), `GET /api/v1/shadow`, the *Shadow traffic* UI screen, compose service `shadow-worker` (profile `shadow`).
- Tests (29 new): gateway 10 (copy holds the redacted request and the answer; streams; rate 0 and 1; no candidate; replay header; failures; JSON format and tool calls; cache hit; over 64 KB; the response does not wait for a slow shadow write), control plane 6 (stored, projected, audited, cleared; unknown deployment and bad rates refused; the database CHECK), worker 9 on chDB (replay headers and body, cost from catalog prices, agreement values, redelivery leaves one row, error/fallback/timeout rows, gateway or catalog down → retried, answers redacted, undecodable → dead letter), report 4 on chDB (every number worked out by hand, a duplicate counted once, filters and window, a candidate that never answered). Breaking the code on purpose (no replay-header check, always sampling, no size limit, no shadow deployment check, no replay header, no redaction, no `FINAL`, failed replays counted in agreement) failed tests each time. Migration 0008 down and up again: clean.
- Full suite 796 passed (ClickHouse tests on chDB), 1 known failure (pub/sub on the stand-in Redis); lint and mypy clean; UI format, lint, typecheck and `next build` pass.
- Live (gateway + mock providers + control plane, trace worker and shadow worker sharing chDB in the D7 launcher + UI): 34/34 checks. 8 requests sent; exactly the 5 eligible ones copied (not the rate-0 route, the JSON request or the marked replay); no email in the stream or in stored answers; report 5 pairs, agreement 4/5 (the echo answers match, the "hello from …" answers do not), costs and Δ consistent, samples newest first; 5 replays traced under `platform-shadow` and served by the candidate, the product team's own trace count unchanged; the UI screen shows the comparison, the team page the policy, the audit log the change.
- **Needs real infrastructure:** a meaningful quality comparison needs real models (OPEN_QUESTIONS item 8); embedding similarity needs TEI (item 11); the compose service runs once a Docker host exists (item 12).

---

## 5. Delivery and presentation (last block)

1. **Full checks:** `ruff format --check`, `ruff check`, `mypy --strict` (now including `apps/refund_agent`), the full pytest suite, the worker suite on chDB, the UI build/typecheck/lint, and migration round trips for `0006`–`0008` and the `orders` database.
2. **Live run (D7 launcher):** control plane + workers on chDB, two gateways, the agent, mocks, the UI. A `validate_final.py` script checks every "done when" above, including "no PII in any log".
3. **Docs:**
   - README: prompts and evals, the agent, the dashboard, the load-test table, shadow, Admin UI setup.
   - Architecture §5.10–§5.15 and §5.18–§5.19, marking what was cut.
   - `02_IMPLEMENTATION_PLAN.md` status rows.
   - A "Build result" section at the end of this file.
   - OPEN_QUESTIONS updated.
4. **Presentation material:**
   - `docs/DEMO_SCRIPT.md`: a 10-minute click-by-click demo. Dashboard → prompt v1/v2 → eval report → promote → agent conversation with a forced fallback → its session view → guardrails (PII echo, blocked topic, JSON repair) → load numbers → shadow report.
   - `docs/PRESENTATION.md`: an outline. Problem → architecture diagram → hot path → the four walkthrough questions (architecture §10) → results → trade-offs and what was cut → what breaks at 10x.
5. **Commits:** offered to the user per part, in the Odoo style of coding guidelines §23, no AI attribution, only after the user says yes.
6. **Cleanup:** stop every process started; delete chDB and anything else downloaded, including caches; scratch files stay out of the repository.

---

## 6. Cut for time (not built in this plan)

| Item | From | What happens instead |
|---|---|---|
| Users, logins, refresh cookies, roles (RBAC) | Architecture §5.6 admin users | One admin token (D2); audit actor `admin` |
| Outbox relay for config and eval jobs | Architecture §5.14, plan Phase 6 | Publish after commit + `resume` endpoint (E3) |
| `llm_judge` and `embedding_similarity` scorers | Architecture §5.11 | OPEN_QUESTIONS items 8 and 11 |
| Eval → deployment `quality_score` update | Architecture §5.11 | Manual; `best_quality` keeps its seeded scores |
| Grafana dashboards, alert rules | Architecture §5.13 | Prometheus metrics exist on the internal port |
| shadcn/ui, TanStack Query, pnpm, Playwright, Vitest | Tech stack §3.8 | Tailwind + Recharts + npm; build/typecheck/lint + scripted page checks |
| k6 | Tech stack §3 | Python load script (L2) |
| Prompt diff view | Architecture §5.19 | Versions side by side |
| A/B routing | Bonus | Not started (the MCP server was built later: `MCP_PLAN.md`) |
| Live VM deployment, Caddy TLS, security scans | Plan Phase 10 | OPEN_QUESTIONS item 12 |

## 7. Risks

| Risk | Plan |
|---|---|
| One day is not enough for everything | Fixed order and cut lines (§2). Each part works on its own; stop at a row boundary. |
| A large team config once all prompt versions are projected | Caps (R3); a separate prompt key in Redis is the fix if it ever matters. |
| Mock results mistaken for real ones | Every mock report and screen is labelled; the README says which numbers need real keys. |
| chDB only works inside one process | The D7 launcher locally; a real ClickHouse server for the deployed demo (OPEN_QUESTIONS item 10). |
| Local load numbers look worse than production | Stated in the README next to the table; rerun on real Redis (OPEN_QUESTIONS item 9). |
| A schema change breaks older trace events or configs | Every new field has a default (as in M3–M5); old JSON still parses, tested. |

---

## 8. Build result (Delivery, 2026-12-26)

Every row of §2 is built; each part's own result is in §4.1–§4.7. The Delivery block (§5) gave:

| Step | Result |
|---|---|
| 1. Full checks | `ruff format --check`, `ruff check` and `mypy --strict` clean (82 files, `apps/refund_agent` included). Full suite with the ClickHouse tests on chDB: **796 passed**, 1 known failure (pub/sub between processes on the stand-in Redis, OPEN_QUESTIONS item 9). Admin UI: format, lint, typecheck and `next build` pass. Migrations `0008 → 0005 → 0008` and the `orders` database `0001 → base → 0001` round-trip cleanly. |
| 2. Live run | Two gateway replicas, the D7 launcher (control plane + trace and shadow workers on one chDB), the eval worker, the refund agent, mock providers and the Admin UI. `validate_final.py` (scratch): **84/84 checks**. Grader contract on both replicas (hooks, OpenAI SDK non-stream and stream, `[DONE]`, tool calls on both wire formats, chaos on each provider and on all, RPM and budget 429s, provider token counts, PII of all four types, blocked topic, cache hit across replicas and isolation across teams, JSON repair and 422); M6a render, pin, promote, rollback, traces; M6b 2 × 2 run, report, promote the winner, 120 calls in the run's session; G3 copies, report, agreement and no email stored; M8 approve, deny, escalate, another customer's order, provider outage with the fallback visible in the session view; M7 dashboard, trace list, detail and PII counts; G2 smoke run (10 streams, 0 errors, p95 58 ms) with both replicas exporting the histogram; G1 every screen, token never in a page, audit log; **no phone, email, Aadhaar or PAN in any of the 7 service logs or the trace stream**. |
| 3. Docs | README (what is built, diagram, test results, eval table, walkthrough answers, known limitations); architecture §5.6, §5.14 and §5.19 as built; `02_IMPLEMENTATION_PLAN.md` status rows for phases 8–10 and the deliverables checklist; OPEN_QUESTIONS updated. |
| 4. Presentation | `docs/DEMO_SCRIPT.md` (10 minutes, click by click) and `docs/PRESENTATION.md` (outline). |
| 5. Commits | Offered to the user, one per part; nothing committed without a yes. |
| 6. Cleanup | Every process started for the run stopped; scratch keys and tokens deleted. chDB and its download cache are deleted once the user no longer needs a local demo. |

**Found during the live run (validator mistakes, not product bugs):** the test hooks are served by the control plane (Caddy routes `/api/*` there), not the gateway. And an eval run on a team that had already called the gateway before its prompt existed failed with `prompt_not_found` on every job: without pub/sub the running gateway keeps that team's earlier config. That is OPEN_QUESTIONS item 9 again. The run passes when the team is set up before its first request, as the G1 check does.
