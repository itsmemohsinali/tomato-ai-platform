# Open questions

Decisions that are deliberately left open. Each one names what it blocks and what the options are. Settle every row marked **before submission** before the project is handed in.

Items 8–12 list everything in [FINAL_DAY_PLAN.md](FINAL_DAY_PLAN.md) that cannot be built or proven on this machine. Features cut only for time are listed in that plan's §6, not here.

**Status after delivery (2026-12-26):** everything that can run on this machine is built and checked (FINAL_DAY_PLAN §8: 796 tests, live run 84/84). What is left is in the table below. Items 8, 9, 11 and 12 are the ones that matter most: real keys, real Redis 8, the embedding server and a Docker host. One Docker host with keys settles all of 5, 6, 9, 10, 11 and 12.

| # | Question | Status | Blocks |
|---|---|---|---|
| 1 | Gemini is listed but has no key | **Closed (2026-12-27):** the live gateway has a Gemini key | Chaos test on two providers |
| 2 | Postman contract collection | Open, build at the end if needed | Nothing |
| 3 | Public-key endpoint (JWKS) | Open | Nothing |
| 4 | Meaning match (semantic layer of the M4 cache) | **Closed (2026-12-27):** built, see [M4_PLAN.md](M4_PLAN.md) §8 | Nothing |
| 5 | How to test the meaning match on this machine | **Closed (2026-12-27):** real model in a throwaway environment; no vector search needed ([ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md)) | Nothing |
| 6 | Compose end-to-end suites | **Closed:** 22 of 22 passed on the server on 2026-12-27 | Final proof |
| 7 | Blocked topics by meaning (M5b) | **Closed (2026-12-27):** measured and left out, it refuses normal questions | Nothing |
| 8 | Real LLM provider keys | **Partly closed (2026-12-27):** Gemini answers on the live gateway, and the refund agent handled 7 of 7 cases with it. The Anthropic key is set but its account has no credit yet | Real eval report (M6), shadow quality (G3), judge scorer, fallback between two companies |
| 9 | A real Redis 8 (pub/sub between processes, real latency) | Open, **before submission** | "Promote within 1 s" live proof (M6), live config push, load-test numbers (G2) |
| 10 | A ClickHouse server for the live demo | Open, **before the presentation** | Dashboard, traces and sessions shown live by a deployed stack (M7, G1) |
| 11 | The TEI embedding server | In compose for the cache since 2026-12-27; its first run on the Docker host is open, **before submission** | Embedding-similarity scorer (M6), shadow similarity (G3) |
| 12 | Where the stack is deployed and demoed | Open, **before the presentation** | Live URL, real load numbers, TLS, security scans |

---

## 1. Gemini is listed but has no key

`/api/eval/providers` lists `gemini`, but the gateway has no Gemini key. If the graders send `fail-provider=openai,anthropic`, nothing can serve the request and the gateway returns 503.

**Options:**
- List only providers that have credentials.
- Add a Gemini key.

Source: [M2_PLAN.md §6](M2_PLAN.md).

## 2. Postman contract collection

[03_TECH_STACK.md](03_TECH_STACK.md) plans a Postman collection that mirrors the graders' calls and runs in CI. The brief does not require it. The same calls are already covered by pytest with the OpenAI SDK.

**Decision so far:** build it at the end, only if needed.

## 3. Public-key endpoint (JWKS)

[01_ARCHITECTURE.md](01_ARCHITECTURE.md) has the gateway hold only the public key, published through JWKS and rotated by `kid`. The brief does not require it. Today the gateway reads the public key from its settings.

**Decision so far:** keep it open and do not build it unless asked.

## 4. Meaning match (semantic layer of the M4 cache)

The M4 cache has two layers ([M4_PLAN.md](M4_PLAN.md)):

| Layer | What it catches | Needs |
|---|---|---|
| Exact match | The same question, word for word, in the same conversation | Redis GET/SET only |
| Meaning match | The same question slightly reworded ("How do I cancel my order?" / "Hi, how can I cancel my order please?") | Redis GET/SET and the TEI embedding server |

**Closed (2026-12-27).** Both layers are built. The meaning layer needs no vector search: measurements with the real model showed that similarity alone is unsafe, so the lookup goes by the question's telling words and the embedding confirms it ([ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md)).

## 5. How to test the meaning match on this machine

**Closed (2026-12-27).** The full ONNX model (470 MB, the file the server's container loads) ran in a throwaway environment that was deleted afterwards. Without vector search, the stand-in Redis covers every other part. The `embeddings` container itself is checked on the Docker host.

## 6. Compose end-to-end suites

**Closed (2026-12-27).** `bash infra/e2e.sh` on the server: 22 of 22 passed in 80 s, with fake providers, real Redis 8, ClickHouse and the real embedding model. The first run had 19 tests, all passed. With the three MCP server tests added, one older cache test failed once: it read the per-minute totals before ClickHouse had filled them. The test now waits for them. The history is below.

`tests/e2e` (including `test_limits.py` and `test_cache.py`) needs the full compose stack, and this machine has no Docker. Nothing has been checked with real provider keys either.

**Options:** run them in CI, or on a machine with Docker, before submission.

**Update (2026-12-27):** `bash infra/e2e.sh` runs them on the server in a temporary copy with fake providers. Tried here first without Docker, against two gateways, the stand-in stores and a small proxy: 16 of 19 pass. The other three need the embedding model (1) or Docker (2).

**Update (2026-12-25):** the final-day plan adds `tests/e2e/test_guardrails.py` (already written) plus e2e checks for prompts, evals, the agent and shadow traffic. All of them wait on the same Docker host (item 12).

## 7. Blocked topics by meaning (M5b)

The M5 blocked-topics policy has two layers ([M5_PLAN.md](M5_PLAN.md)):

| Layer | What it catches | Needs |
|---|---|---|
| Keyword | The topic word, its plural, or the phrase ("politics", "crypto trading") | Nothing new |
| Meaning | The topic in other words ("who should I vote for" for `politics`) | The TEI embedding server |

**Decided (2026-12-24):** split M5. M5a builds the keyword layer now; M5b adds the meaning layer together with M4b. M4b computes an embedding of the last user message for the cache anyway, so one embedding serves both, and both need the same test setup (item 5).

**Status (2026-12-24):** M5a is built: the keyword layer is live (`M5_PLAN.md` §7).

**What it costs:** a blocked-topic prompt that never uses the topic word is not refused.

**Closed (2026-12-27): not built.** The real model was tested first and wrongly refuses normal customer questions ([M5_PLAN.md](M5_PLAN.md), section M5b). A team can add related words to its list (`vote`, `election`). Judging topics with an LLM is the likely way forward; it needs real keys (item 8) and adds cost and delay to each request.

## 8. Real LLM provider keys

**Why it is open:** everything so far runs on mock providers. Mocks answer by fixed rules, so they prove the plumbing (routing, billing, traces, the eval pipeline, the agent loop), but **not** how good a prompt or a model is.

**What waits on it:**

| Part | Without real keys (built here) | Needs real keys |
|---|---|---|
| M6 evals | Pipeline, scoring, report, promote. Numbers come from the mock refund rules and are labelled "mock providers". | The real `refund-decision` v1 vs v2 × 2 models report (accuracy, latency, ₹) for the README and the presentation |
| M6 `llm_judge` scorer | Not built (FINAL_DAY_PLAN §6) | A judge model that is not one of the candidates (rule from plan §3.6) |
| M8 agent | Full loop with scripted tool calls; rules enforced in code | Whether a real model picks the right tools, follows the prompt and resists injection |
| G3 shadow | Latency, cost and text-overlap agreement on mocks | A meaningful quality comparison of a candidate model |
| M5 JSON on Anthropic | Instruction + repair tested on mocks | How often a real model needs the repair call |
| M2 fallback | Chaos tests on mocks | One real cross-provider fallback, shown live |

**Options:**
- (a) Two keys (for example OpenAI + Anthropic) with small spend caps on the provider side.
- (b) Three keys (adds Gemini), which also settles item 1.

**Cost estimate:** one eval run of 30 cases × 4 variants = 120 small calls. With the repair retry at most 240, plus about 20 agent conversations of up to 8 calls each. With small models that is well under ₹100. Set a team budget on `platform-evals` anyway.

**Steps once keys exist:**
1. Put the keys in `.env` (`TOMATO_PROVIDER_API_KEYS__…`), never in the repository.
2. Point the catalog at the real base URLs (`seed-catalog` with the real tiers).
3. Run the `refund-decision` eval (v1, v2 × the two small models) and save the report in the README.
4. Run 5 scripted agent conversations (approve, deny, escalate, injection attempt, chaos fallback) and keep their session links for the demo.
5. Turn on shadowing for one route at `sample_rate` 0.2 for a few minutes and save the report.

## 9. A real Redis 8 (pub/sub between processes, realistic latency)

**Why it is open:** the local stand-in Redis (fakeredis) handles strings, hashes, Lua and streams, but:
- it does **not** deliver pub/sub messages to other processes (the known failing test `test_team_update_pushed_over_pubsub_applies_without_restart`);
- it is single-threaded Python, so its latency is far from real Redis.

**What waits on it:**
- **M6 "promote without a deploy, within 1 s":** promote publishes the new team config. Locally, tests apply the published message in-process; the live proof (two running gateways switch at once) needs real pub/sub.
- **Live config changes in general** (budgets, routes, topics, prompts, made from the Admin UI or the API) reaching running gateways without a restart. This includes an eval run started for a team whose prompt was created after the team's first gateway request: the running gateway does not know the prompt yet, and every job fails with `prompt_not_found` (seen in the delivery live run). Locally the gateways are restarted after `project-all`, and the G1 live check makes every change before a team's first gateway request. Key revocation does not wait on this: the gateway reads the revocation marker from Redis on every request.
- **G2 load numbers:** closed on 2026-12-27. On the server with Redis 8, p95 is 35 ms at 50 non-stop streams (README table).

**Options:** the same three as item 5: Docker Desktop, a portable Redis 8 build (deleted after testing), or CI / the deployment VM (item 12). One real Redis 8 settles items 5 and 9 together.

**Steps once it exists:**
1. Point `TOMATO_TEST_REDIS_URL` and the live env at it; run the full suite. The pub/sub test should then pass.
2. Live: two gateways, promote `refund-agent` v1 → v2, and measure the time until both serve v2. The target is under 1 s.
3. Done (2026-12-27): `bash infra/loadtest.sh` on the server, p95 35 ms at 50 streams with two gateways.

## 10. A ClickHouse server for the live demo

**Why it is open:** ClickHouse has no Windows build. Here it runs only as the embedded chDB engine, which lives **inside one process**. Tests run on it, and the final-day plan uses a scratch launcher that puts the control plane and the workers in one process for a local demo (FINAL_DAY_PLAN D7). A normal deployment runs the ClickHouse server, which every service reaches over HTTP.

**Status (M7 built):** the dashboard and trace queries are tested on chDB, and were shown live here with the scratch launcher (option c). A deployed stack still needs a server. The delivery live run (FINAL_DAY_PLAN §8) used the same launcher. chDB is deleted after delivery, so a local presentation means downloading it again (option c).

**What waits on it:**
- The dashboard, trace list, trace detail and session view served by the **deployed** stack (M7, G1).
- `tests/e2e` checks that read ClickHouse.

**Options:**
- (a) The compose stack on a Docker host (item 12). The ClickHouse service and schema files are already in `infra/`.
- (b) A managed ClickHouse service.
- (c) Present locally with the scratch launcher. This works, but chDB must be downloaded again (about 600 MB) and deleted after the presentation.

## 11. The TEI embedding server

**Why it is open:** the embedding model (`multilingual-e5-small`, served by TEI) runs in a container, and there is no Docker here.

**What waits on it:**
- The `embedding_similarity` eval scorer (M6).
- Embedding similarity in the shadow report (G3; text overlap is used until then).

**Options:**
- (a) Compose on a Docker host (item 12).
- (b) A small ONNX copy of the model in a throwaway environment, deleted after use (item 5).

## 12. Where the stack is deployed and demoed

**Why it is open:** the brief expects a working deployment, and the presentation needs a stable place to show it. This machine has no Docker, no real Redis, no ClickHouse server and no TEI.

**What waits on it:** items 6, 9, 10 and 11 in one go. Also:
- a live URL with TLS (Caddy);
- the security scans (`pip-audit`, Trivy, gitleaks);
- running the contract and chaos suites against the live URL (plan Phase 10).

**Options:**
- (a) A small cloud VM (4 vCPU, 8 GB RAM) with Docker: `docker compose up` with the existing `infra/` files.
- (b) Docker Desktop on this machine (needs admin rights), with no public URL.

**Steps once a host exists:**
1. Copy `.env` with the real keys (item 8) and the admin token.
2. Run `docker compose up -d`, run migrations, `seed-catalog`, `create-team` for the internal teams, and the agent seed.
3. Run `tests/e2e` against it (item 6).
4. Do the item 9 checks, rerun the load test, and update the README numbers.
5. Rehearse `docs/DEMO_SCRIPT.md` against the live URL.
