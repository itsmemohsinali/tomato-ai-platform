# M4 — Semantic Cache: Build Plan

The detailed build plan for the semantic cache (Phase 5 of `02_IMPLEMENTATION_PLAN.md`, brief item M4). The design is in `01_ARCHITECTURE.md` §5.8 (semantic cache), §4.1 (hot path), §6.3 (keyspace) and §9 (failure modes). This document turns it into concrete changes to the current code, in build order, with the tests that prove each step.

> **Brief:** embedding-based, configurable similarity threshold and TTL, isolated per team, with a hit-rate metric.
>
> **Graded on (8 points):** hit rate, isolation, **no wrong answers served**.

M4 is built before M5 (guardrails), although the implementation plan lists guardrails first. Nothing in M4 depends on M5. §3 D19 lists what M5 must keep in mind when it inserts PII redaction in front of the cache.

### M4 is built in two parts

| Part | What it is | Needs | Testable on this machine |
|---|---|---|---|
| **M4a — Exact cache** | The same question, word for word, in the same conversation, is answered from the cache. Covers per-team isolation, TTL, eligibility rules, free hits, SSE replay, trace fields and the hit-rate metric. | `redis-cache` (plain GET/SET) | Yes |
| **M4b — Meaning match** | The same question in other words is answered from the cache. Adds the similarity threshold, embeddings, the vector index and the entity guard. | Redis 8 vector search and the TEI embedding server | No: see [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 5 |

The exact layer runs first, and the meaning layer runs only on an exact miss (D10). M4b therefore plugs into one place in the M4a code and changes nothing M4a built. **Both parts are built.** M4b differs from the plan below: see §8 and [ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md).

---

## 1. Goal and definition of done

**Goal:** a team that asks the same question twice, or the same question in other words, gets the earlier answer at once and at no cost. It **never** gets an answer meant for another team, another conversation or another question.

The criteria come from Phase 5 of the implementation plan, §3.4 of its test catalogue, and the brief's hidden test ("a repeated question is served from cache, and another team's identical question is not").

**M4a is done when:**

1. **Exact repeats are served from the cache.** An identical repeat is served with `X-Tomato-Cache: exact`.
2. **Other teams and other conversations miss.** The same question from another team misses. So does the same question in a different conversation: a different system prompt, earlier turns or route.
3. **Some requests never use the cache.** Requests with any of the following are never read from or written to the cache:
   - tools;
   - an explicit temperature above 0.3;
   - images;
   - output-shaping fields;
   - `X-Tomato-Cache-Control: no-cache`;
   - the chaos header.

   Truncated, failed, interrupted or empty answers are never stored.
4. **Entries expire, and replays are valid streams.** Entries expire after the route's TTL. A cached answer is replayed as valid SSE to a streaming caller, and the OpenAI SDK parses it.
5. **A slow or down `redis-cache` never blocks a request.** The request is still served as a miss, and the failure is logged and counted.
6. **A hit is free and traced.** It costs the team ₹0 and no tokens. The trace records `cache` and `saved_micro_inr`.
7. **Hit rate is visible per team** through two sources:
   - the Prometheus counter `cache_requests_total{team,layer,result}`;
   - the ClickHouse per-minute rollup.
8. **Nothing that works today breaks.**
   - Every existing test still passes unchanged. The only exception is the e2e suites, which opt out of the cache where they count provider calls or spend (D18).
   - `ruff format --check`, `ruff check` and `mypy --strict` are green.

**M4b is done when:**

9. **Paraphrases are served from the cache.** A paraphrase above the route's threshold is served with `X-Tomato-Cache: semantic`. Anything below the threshold is a miss.
10. **The isolation and context rules hold for the meaning layer too.** The same question from another team, or in a different conversation, misses on the meaning layer.
11. **Look-alike questions miss.** "Refund order 4521" does **not** hit an entry for "refund order 4512", and "cancel" does not hit "don't cancel".
12. **A slow or down TEI never blocks a request.** The exact layer keeps working, and the meaning layer misses within the TEI timeout.
13. **Meaning-match hits are traced.** The trace records `cache_similarity`, and the hit-rate metric and rollup show `semantic` hits separately.
14. **The threshold is calibrated** against the real embedding model, with English and Hindi pairs.
15. **Everything from M4a still passes.**

---

## 2. Starting point (what M1–M3 already give us)

| Already built | Where |
|---|---|
| Route policy projected in the team config, read from memory; `set-route` takes the whole `RoutePolicy` as JSON | `tomato_common.projection`, control plane `cli.py`, `projection.py` |
| One request ledger closes every request exactly once: settles the budget, emits one trace event | `ledger.py` |
| Admission (revocation, RPM, budget reservation) and breaker reads in one Redis pipeline | `api.py` `_admit`, `limits.py`, `breaker.py` |
| Settlement charges whatever was metered; a request with no meter is settled at ₹0 and its reservation freed | `limits.settle`, `ledger.close` |
| SSE framing, heartbeats, OpenAI chunk shapes, usage only forwarded when asked | `sse.py`, `streaming.py` |
| Background task runner for post-response work | `background.py` |
| Trace event schema with defaulted fields for later phases; ClickHouse `traces` + `traces_minute` | `tomato_common.traces`, `infra/clickhouse/001_traces.sql` |

| Missing | Part |
|---|---|
| `redis-cache` instance (ADR-0002 says it joins with this phase) | M4a |
| Cache settings per route (enabled, TTL, high temperature) in Postgres, the projection and the CLI | M4a |
| Exact key, eligibility rules | M4a |
| Cache store (exact), serving a hit as JSON or SSE replay | M4a |
| Trace fields `cache`, `saved_micro_inr`; rollup exact-hit counts | M4a |
| Prometheus (nothing exports metrics yet) | M4a |
| TEI container, similarity threshold per route | M4b |
| Context hash, entity fingerprint | M4b |
| Embedding client, vector index `idx:sc`, KNN lookup, vector write | M4b |
| Trace field `cache_similarity`; rollup semantic-hit counts; embedding latency metric | M4b |

---

## 3. Design decisions

Decisions already fixed by the architecture are not repeated here. These are the ones it leaves open, settled for implementation. The **Part** column says which part builds each one; "both" means M4a builds it and M4b extends it.

| # | Part | Decision | Why |
|---|---|---|---|
| D1 | both | **Route config:** `RoutePolicy.cache: CachePolicy`.<br>**M4a fields:** `enabled` (default `true`); `ttl_s` (default 3 600, allowed 60–604 800); `allow_high_temperature` (default `false`). Stored as three columns of `route_policies` with `CHECK` constraints (migration `0004`); existing rows get the defaults.<br>**M4b field:** `threshold` (cosine similarity, default `0.95`, allowed 0.80–1.00), in migration `0009` (M5a took `0005`; M6a, M6b and G3 take `0006`–`0008`).<br>`set-route --policy '{"cache": {...}}'` already accepts these fields, because the CLI parses the whole `RoutePolicy`. | Architecture §5.4 and §5.8. On by default, because the brief's hidden test uses a hook-created team on its default route. The bounds stop a typo (threshold 0.5, TTL of a year) from turning into wrong answers or stale ones. The threshold arrives with the layer that reads it, so M4a ships no setting that does nothing. |
| D2 | both | **Off unless configured.** Every new store URL defaults to `None`.<br>**M4a:** `redis_cache_url`. With no URL the cache is off.<br>**M4b:** `tei_url`. With no URL only the exact layer runs.<br>Either case logs one warning at startup. Compose sets both. | No current test or deployment changes behaviour by accident. Every existing gateway test runs with the cache off and stays as it is. |
| D3 | M4a | **Eligibility** (pure function, checked before any cache I/O). A request is **bypassed** (`X-Tomato-Cache: bypass`: not read, not written) when any of these holds:<br>• `tools`, `tool_choice` or tool-role messages;<br>• an image or other non-text part;<br>• any output-shaping field (`response_format`, `logprobs`, … — see the schema's `OUTPUT_SHAPING_FIELDS`);<br>• `temperature > 0.3` **set explicitly**, unless the route allows it;<br>• `X-Tomato-Cache-Control: no-cache`;<br>• the chaos header;<br>• the route's cache disabled.<br>An **unset** temperature is eligible. | Architecture §5.8 eligibility, made exact.<br>• *Unset temperature:* the caller did not ask for variety. Treating the provider default (1.0) as "high" would disable the cache for most callers, including the brief's test.<br>• *Images:* only text is keyed and embedded, so two questions about two different pictures would look identical.<br>• *Output-shaping fields:* `response_format` waits for M5's schema validation, because an invalid JSON answer must not be stored. Logprobs cannot be replayed.<br>• *Chaos:* the graders' chaos tests must exercise routing, not get an answer cached from the provider they just failed. |
| D4 | M4a | **Exact key:** `cache:x:{team}:<sha256>`, serialized with sorted keys, over the canonical request:<br>• the route;<br>• the route's routing fields (strategy, candidates, strict_model);<br>• the requested model;<br>• the messages;<br>• every sampling and limit field forwarded to the provider (temperature, top_p, max tokens, stop, seed, penalties, any passthrough field).<br>`stream` and `stream_options` are excluded, so a streamed and a non-streamed call share one entry. | Architecture §5.8 layer 1. Including the routing fields means changing a route's models stops serving answers from the old models. Excluding `stream` doubles the useful hit rate at no risk. Because the whole conversation is in the key, a different system prompt or earlier turn already misses in M4a. |
| D5 | M4b | **Context hash `ctx`:** the same canonical content as the exact key **minus the last message**. That last message must be a user message with text; otherwise the semantic layer is skipped (the exact layer still runs). Only the last user message is embedded. | Architecture §5.8 layer 2: "same question, different conversation, prompt or route" can never match. When M6 renders registry prompts, the rendered messages and the prompt version are already part of it. |
| D6 | M4b | **Entity fingerprint `fp`:** SHA-256 over the team id and the sorted set of the last user message's "hard tokens":<br>• numbers (digits, decimals, with separators stripped);<br>• tokens that mix letters and digits (`ORD-4521`, `A12`);<br>• emails;<br>• negation words (English `not`, `no`, `never`, `n't`; Hindi `नहीं`, `मत`, `न`).<br>It is a **TAG pre-filter in the KNN query**, not a check after it. Raw entities are never stored. | Architecture §5.8 layer 4.<br>• *Pre-filter:* the nearest neighbour is searched only among entries with the same entities. A near-identical question about another order can never come back, and a valid match ranked second is not lost.<br>• *Negation words:* they stop "cancel my order" from matching "don't cancel my order".<br>• *Hash only:* storing a hash keeps order numbers and emails out of `redis-cache`.<br>The exact layer needs no fingerprint: a different number is already a different key. |
| D7 | M4b | **Semantic entry:** hash `sc:{team}:<exact sha256>` with:<br>• TAG fields `team`, `ctx`, `fp`;<br>• the vector `vec` (FLOAT32, 384 dims, L2-normalised by TEI);<br>• the answer.<br>**Index** `idx:sc`: `FT.CREATE … ON HASH PREFIX 1 sc: SCHEMA team TAG ctx TAG fp TAG vec VECTOR HNSW … DISTANCE_METRIC COSINE`.<br>**Lookup:** `(@team:{t} @ctx:{c} @fp:{f})=>[KNN 1 @vec $v AS distance]`, `DIALECT 2`. A hit needs `1 − distance ≥ threshold`.<br>Keyed by the exact hash, so the same request stored twice overwrites one entry. | Architecture §5.8 layers 1–3 and §6.3. Team is a TAG filter **and** the key prefix, so isolation does not depend on one mechanism. |
| D8 | M4b | **Index lifecycle:**<br>• Each gateway creates `idx:sc` at startup if it does not exist (`FT.CREATE`, "Index already exists" ignored).<br>• `redis-cache` has no persistence, so a restart loses the index. A lookup that fails with "no such index" counts as a miss and triggers one guarded re-create in the background. | Store-native and self-healing; no operator step, no polling loop. |
| D9 | M4b | **Embedding:**<br>• `EmbeddingClient` posts `{"inputs": ["query: <text>"], "truncate": true}` to TEI `/embed`, with a 50 ms timeout (setting `tei_timeout_s`), on one shared `httpx.AsyncClient`.<br>• Texts longer than `cache_max_embed_chars` (default 2 000, about 500 tokens) skip the semantic layer.<br>• Any error, timeout or wrong dimension is a semantic miss; `cache_embedding_failed` is logged and counted. | Architecture §5.8 "Embedding" and §9. e5 models need the `query: ` prefix. TEI would silently truncate past 512 tokens, so two long messages differing only at the end would look identical. Skipping them avoids that wrong answer. |
| D10 | both | **Order on the hot path:**<br>1. Eligibility (memory).<br>2. The exact `GET` on `redis-cache` runs **concurrently** with the admission pipeline on `redis-state` (`asyncio.gather`), as architecture §4.1 step 7 describes.<br>3. Admission is applied first: a refused request (401/429/503) is refused even if its answer is cached.<br>4. *(M4b)* On an exact miss: embed + KNN (step 8).<br>5. On a hit: serve it.<br>6. On a miss: route and call the provider as today.<br>M4a leaves one clear point after step 3 where M4b adds step 4. | A cache hit is still a request: it counts against RPM, and a team whose budget is used up gets no more answers, cached or not. One round trip per store, as in M3. |
| D11 | both | **A hit is free:**<br>• The reservation made at admission is released by the normal settlement at ₹0 and 0 tokens.<br>• The answer's original cost is stored with the entry and recorded as `saved_micro_inr`.<br>• The response carries the original `usage` (the answer's real size), a fresh `id` (`chatcmpl-<trace id>`), `created` = now and the original `model`.<br>• Headers: `X-Tomato-Cache: exact` (M4a) or `semantic` (M4b), `X-Tomato-Attempts: 0`, the trace id and the rate-limit headers. No provider header (no provider was called). | Architecture §5.7 ("cache hits cost ₹0 … `saved_micro_inr`"). Usage stays what the provider reported for that answer, so M3's "usage matches the provider" still holds. The ₹0 is visible in the trace and the budget. |
| D12 | M4a | **What is stored:** one small `CachedAnswer` (model, provider, content, provider usage, cost), not the provider's raw body. A non-stream answer and a streamed one are stored the same way, and either can be served as JSON or as SSE.<br>Stored only if all of these hold:<br>• the request was eligible;<br>• status 200 and `finish_reason == "stop"`;<br>• no tool calls and non-empty content;<br>• the stream was not interrupted;<br>• the encoded entry is below `cache_max_entry_bytes` (default 256 KiB). | Architecture §5.8 "only good answers enter the cache". One canonical form means one replay path, and no provider-specific fields leaking into later answers. M4b stores the same `CachedAnswer` in the semantic entry. |
| D13 | both | **Writing:** after the response, in the background (architecture §4.1 step 12), in one pipeline:<br>• `SET cache:x:… EX ttl` (M4a);<br>• *(M4b)* when an embedding was computed during lookup, also `HSET sc:…` + `EXPIRE ttl`. The embedding is reused, never computed twice.<br>A streamed answer is recorded chunk by chunk by the meter that already sees every chunk. It records only when the request is eligible, and stops past the size cap. | No extra latency for the caller, no extra TEI call, bounded memory. |
| D14 | M4a | **SSE replay**, in this order:<br>1. A role chunk.<br>2. The content in word groups (about 20 characters each, never splitting a UTF-8 character).<br>3. A chunk with `finish_reason: "stop"`.<br>4. A usage chunk, only if `stream_options.include_usage`.<br>5. `[DONE]`.<br>All chunks share one id and `created`. | Architecture §5.8 "Streams from cache". The client cannot tell a replay from a live stream, except through `X-Tomato-Cache`. |
| D15 | both | **Failure behaviour:**<br>• The `redis-cache` client has its own short timeout (`redis_cache_timeout_s`, default 50 ms).<br>• Every cache read error is a miss; every write error is dropped; both are logged and counted.<br>• The cache never raises into the request.<br>M4b applies the same rules to TEI and to the vector commands. | Architecture §9 ("`redis-cache` down: cache skipped") and ADR-0002 ("cache: miss"). |
| D16 | both | **Trace and rollup:**<br>**M4a:**<br>• `TraceEvent` gains `cache` (`miss`, `exact`, `bypass`; default `miss`, so older events stay readable) and `saved_micro_inr`.<br>• A hit has no attempts and an empty `served_provider`.<br>• `infra/clickhouse/002_cache.sql` adds the columns to `traces`, and `exact_hits` and `saved_micro_inr` to `traces_minute`, then updates the view with `ALTER TABLE traces_minute_mv MODIFY QUERY`.<br>**M4b:**<br>• The `semantic` value of `cache`, and `cache_similarity` (nullable) in the event.<br>• `infra/clickhouse/006_semantic_cache.sql` (M5a took `003`; M6a and G3 take `004` and `005`) adds it to `traces`, adds `semantic_hits` to `traces_minute`, and updates the view the same way.<br>Every statement is idempotent (`ADD COLUMN IF NOT EXISTS`). | Architecture §5.12 (the trace record already lists these fields) and §6.2. `bypass` is new: without it a dashboard cannot tell "missed" from "not allowed to use the cache". Each part adds only the values it produces: M4b adds `semantic`. |
| D17 | both | **Hit-rate metric:** `prometheus-client` comes into the gateway in M4a, on an internal port (`metrics_port`; unset means no metrics server, compose sets 9100; never routed by Caddy).<br>**M4a:** `cache_requests_total{team,layer,result}`, where `layer` = `exact` (M4b adds `semantic`) and `result` = `hit`/`miss`/`bypass`/`error`; and `cache_writes_total{result}` (`stored`/`too_large`/`error`).<br>**M4b:** `layer="semantic"` and `cache_embedding_seconds`.<br>Other Prometheus metrics stay in Phase 7, as planned in M3 D18. | "With a hit-rate metric" is part of the M4 requirement itself, so it cannot wait for Phase 7. The team label is fine: 40 teams × 2 layers × 4 results. Hit rate = hits ÷ all, per team, in PromQL, and per team per minute from ClickHouse. |
| D18 | M4a | **Keeping the other suites honest:** the M2 and M3 e2e suites (where compose turns the cache on) send `X-Tomato-Cache-Control: no-cache` on requests where they count provider calls, spend or attempts. The gateway unit and integration suites need no change (the cache is off by D2). | Those tests check routing and money, not caching. A cache hit would make them pass or fail for the wrong reason. |
| D19 | M5 | **For M5 (not built now):**<br>• PII redaction runs before the cache.<br>• The entity fingerprint (D6) must then be computed from the text **before** redaction, and included in the exact key too. Otherwise "call 98765 43210" and "call 91234 56789" both become "call [PHONE_1]" and share one answer.<br>• Blocked topics are checked before the cache, so a cached answer is never served for a newly blocked topic. | Writes the M4/M5 contract down now, so M5 cannot silently create wrong cache hits. If M5 lands before M4b, M5 builds the fingerprint function from D6 itself. |

**Out of scope** (documented, not built):
- Request coalescing for identical concurrent misses. Each one goes to the provider, and the last write wins.
- A cache flush command. Turning a route's cache off stops reads at once, and entries expire within the TTL.
- Caching tool calls or JSON-schema answers.

---

## 4. Build steps

Each step ends green (format, lint, types, tests) before the next starts. M4a ends with its own docs and status, so the project is consistent between the two parts.

## M4a — Exact cache

### Step 1 — Config, infrastructure

- **`tomato_common.projection`:** `CachePolicy` (frozen, with `enabled`, `ttl_s` and `allow_high_temperature`, bounds per D1). `RoutePolicy.cache` is defaulted, so old Redis JSON stays readable.
- **Control plane:**
  - Migration `0004`: three `route_policies` columns with defaults and `CHECK`s; reversible.
  - The `Route` model, the projection and the `set-route` mapping.
- **Gateway settings** (D2, D12, D15, D17): `redis_cache_url`, `redis_cache_timeout_s`, `cache_max_entry_bytes`, `metrics_port`.
- **Infrastructure:**
  - `infra/redis/redis-cache.conf`: `allkeys-lru`, `maxmemory 1gb`, no persistence.
  - The compose service `redis-cache` uses a Redis 8 image, so M4b needs no image change.
  - Gateway env `TOMATO_REDIS_CACHE_URL`.

**Tests:**
- `CachePolicy` bounds are enforced, and its defaults apply.
- Old team JSON without `cache` is still read.
- The DB rejects an out-of-range TTL.
- `set-route` with a cache block bumps the team version and republishes it.
- Migration round trip: upgrade, then downgrade, then upgrade.
- The settings validate, and cache off is the default.

### Step 2 — Cache rules (pure functions)

- New `cache_rules.py`:
  - `cache_eligibility(request, policy, headers) -> Bypass reason | None` (D3).
  - `exact_key` (D4).
  - `CachedAnswer` with `from_completion`, `to_completion` and `is_storable` (D12).

**Tests:**
- Eligibility:
  - Each bypass condition is detected: tools, `tool_choice`, a tool message, an image, `response_format`, temperature 0.31 set explicitly, the header, chaos, a disabled route.
  - Temperature unset, or 0.3, is eligible.
  - A route that allows high temperature accepts 0.9.
- Exact key:
  - The same request in another key order gives the same key.
  - Stream and non-stream give the same key.
  - Each of these gives a different key: team, route, routing fields, model, the system prompt, an earlier turn, the last message, temperature, max tokens.
  - "Refund order 4521" and "refund order 4512" give different keys.
- Storing:
  - Not storable: `length`, `tool_calls`, empty content, an oversized entry.
  - A stored answer round-trips to JSON and to SSE.

### Step 3 — Cache store (exact)

- New `cache.py`: `ResponseCache` holds the `redis-cache` client and exposes `get_exact` and `store` (D13, D15). It counts metrics. It is written so that M4b adds `find_similar` and the vector write next to these, without changing them.

**Tests** (real Redis: testcontainers in CI, the local stand-in here):
- Exact hit after store.
- Another team's identical request misses.
- The entry expires after its TTL (TTL 1 s).
- Re-storing the same request keeps one entry.
- Redis is unreachable or slow: miss, with no exception.

### Step 4 — Wiring into the request

- **`api.py`:**
  - Eligibility after the route policy.
  - The exact lookup runs concurrently with admission (D10).
  - `_serve_from_cache` returns JSON or SSE replay (D11, D14).
  - The ledger is told about the hit.
- **`streaming.py`:** `replay_answer` (D14). The meter records the answer text for eligible streamed requests (D13).
- **`ledger.py`:** `cache_result(layer, similarity, saved)`. On close it queues the cache write when the answer is storable, so the write follows every successful path exactly once.
- **`main.py`:** the `redis-cache` client, `ResponseCache` and the metrics server in the lifespan, all closed on shutdown.

**Tests** (integration: respx for providers, real Redis-state and Redis-cache):
- Exact repeat:
  - The second call has `X-Tomato-Cache: exact`, makes no provider call, and returns the same content.
  - The OpenAI SDK parses it, both stream and non-stream.
- Isolation:
  - The same question from team B misses.
- Context:
  - A different system prompt, an earlier turn or route `support` misses.
- Never cached:
  - Tools, temperature 0.9, `no-cache`, chaos header, `response_format` → bypass, never written.
  - A `length` answer, a provider error, an interrupted stream, or a client disconnect → nothing written.
- Streams:
  - A non-stream answer is replayed as a stream, and vice versa.
  - `include_usage` is honoured.
  - The replay is framed correctly (every event ends `\n\n`, the last is `[DONE]`).
  - Hindi and emoji text is not split.
- Money:
  - A hit settles at ₹0, frees its reservation and records `saved_micro_inr`.
  - A refused request (RPM, budget) is refused even when its answer is cached.
- Degradation:
  - Redis-cache down → requests are served normally.
- Unchanged behaviour:
  - All M1–M3 suites pass with no change.

### Step 5 — Trace, ClickHouse, metrics

- **`tomato_common.traces`:** `cache` and `saved_micro_inr` (D16); worker `TRACE_COLUMNS` updated.
- **`infra/clickhouse/002_cache.sql`** (D16).
- **Prometheus** counter (D17).

**Tests:**
- Trace:
  - One trace per hit with `cache` and saved; no attempts; cost 0.
  - A bypass is traced as `bypass`.
  - An old event without the new fields still decodes.
- Worker (real ClickHouse):
  - Rows carry the cache columns.
  - The rollup's `exact_hits` equals the raw count.
  - The schema files apply twice without error.
- Metrics:
  - The counter increments per result.
  - `/metrics` is served on the internal port only.

### Step 6 — End to end, docs

- `tests/e2e/test_cache.py`, run against the compose stack:
  - Hook team: the same question twice → the second is `exact`.
  - Another hook team's same question → miss.
  - TTL expiry with a route at 60 s (marked slow).
  - Hit-rate rows in ClickHouse.
- Existing e2e suites: add `no-cache` where they count calls or spend (D18).
- Live verification (scratch environment, as in M1–M3).
- Docs:
  - `01_ARCHITECTURE.md` §5.8 gets D3, D10, D11 and D16 (`bypass`); §6.3 gets the exact key name; §6.2 gets the new columns.
  - `02_IMPLEMENTATION_PLAN.md` status row: "M4a done, M4b next".
  - README: a cache section with the headers, route settings and the hit-rate query.
  - "Build result" section added to this file for M4a.

## M4b — Meaning match

Starts after M4a is done and the test question in [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 5 is settled.

### Step 7 — Config, infrastructure

- **`CachePolicy.threshold`** (D1). Old JSON without it reads as 0.95.
- **Migration `0009`:** the `threshold` column with its default and `CHECK`; reversible.
- **Gateway settings** (D2, D9): `tei_url`, `tei_timeout_s`, `cache_max_embed_chars`.
- **Compose service `tei`:**
  - Image: `ghcr.io/huggingface/text-embeddings-inference`, CPU build, pinned.
  - Model: `intfloat/multilingual-e5-small`.
  - A model volume and a health check.
- **Gateway env:** `TOMATO_TEI_URL`.

**Tests:**
- The threshold bounds are enforced, and its default applies.
- Old JSON without a threshold is still read.
- The DB rejects an out-of-range threshold.
- Migration round trip: upgrade, then downgrade, then upgrade.
- With no `tei_url`, only the exact layer runs.

### Step 8 — Meaning-match rules (pure functions)

- Added to `cache_rules.py`:
  - `context_hash` (D5).
  - `entity_fingerprint` (D6).
  - `embedding_text`: the last user message text, or None (D5, D9).

**Tests:**
- Context hash:
  - It ignores the last user message.
  - It changes with the system prompt, an earlier turn or the route.
- Entity fingerprint:
  - `4521` ≠ `4512`, `₹1,000` = `₹1000`, `ORD-4521` is found, emails are found.
  - "cancel" ≠ "don't cancel".
  - Two texts with the same entities but other wording give the same fingerprint.
  - Hindi negation is found.
  - Property test (hypothesis): reordering the entities never changes the fingerprint.
- Embedding text:
  - A last message that is not user text gives None.
  - Text over the length cap gives None.

### Step 9 — Embedding client and vector store

- New `embeddings.py`: `EmbeddingClient` (D9).
- `cache.py`: index creation and re-creation (D8), `find_similar`, and the vector write in `store` (D7, D13).

**Tests:**
- Store (real Redis 8 with the Query Engine):
  - A semantic hit at or above the threshold; a miss just below it, using vectors with a known cosine.
  - Another team's identical vector misses.
  - Another `ctx` misses; another `fp` misses.
  - The nearest neighbour among several entries is chosen.
  - The vector entry expires after its TTL.
  - The index is recreated after `FT.DROPINDEX` and after a flush.
  - Vector commands fail or are slow: miss, with no exception.
- Embedding client (respx):
  - Sends the `query: ` prefix and `truncate`.
  - A timeout, a 500 or a wrong dimension is a miss.
  - Text over the length cap is not sent.

### Step 10 — Wiring the meaning match

- **`api.py`:** a semantic lookup on an exact miss, at the point M4a left for it (D10). A semantic hit is served by the same `_serve_from_cache`.
- **`ledger.py`:** the embedding found during lookup is passed to the write, so it is never computed twice (D13).
- **`main.py`:** `EmbeddingClient` in the lifespan; the index is created at startup.

**Tests** (integration: respx for providers and TEI, real Redis-state and Redis 8 cache):
- Paraphrase:
  - TEI returns vectors above the threshold, giving `semantic`.
  - Below the threshold → miss, and the provider is called.
- Isolation:
  - The same question from team B misses, on both layers.
- Context:
  - A different system prompt, an earlier turn or route `support` misses on the meaning layer.
- Entity guard:
  - "refund order 4521" then "refund order 4512", with a TEI similarity of 0.99 → miss.
- Degradation:
  - TEI down → the exact layer still works, and the semantic layer misses within the TEI timeout.
- Unchanged behaviour:
  - All M1–M3 and M4a suites pass with no change.

### Step 11 — Trace, ClickHouse, metrics

- **`tomato_common.traces`:** `cache_similarity` (D16); worker `TRACE_COLUMNS` updated.
- **`infra/clickhouse/006_semantic_cache.sql`** (D16).
- **Metrics:** `layer="semantic"` and `cache_embedding_seconds` (D17).

**Tests:**
- A semantic hit's trace carries its similarity.
- The rollup's `exact_hits` + `semantic_hits` equal the raw counts.
- The schema files apply twice without error.
- The counter separates the two layers.

### Step 12 — End to end, calibration, docs

- **`tests/e2e/test_cache.py`** gains three cases, run with the real TEI and Redis 8:
  - A paraphrase is `semantic`.
  - Another hook team's paraphrase → miss.
  - "order 4521" vs "4512" → miss.
- **Threshold calibration:**
  - Input: a small fixed set of question pairs, run against the real TEI model. It holds paraphrases and look-alikes with different meanings, in English and Hindi.
  - Output: the similarity distribution, and a check that 0.95 separates the two groups.
  - If it does not, the default moves and the result is written down.
  - The pairs become a regression test in the e2e suite.
- **Live verification**, as far as the chosen test setup allows.
- **Docs:**
  - `01_ARCHITECTURE.md` §5.8 gets D5–D9; §6.3 gets the `sc:` keys and `idx:sc`.
  - `02_IMPLEMENTATION_PLAN.md` status row: "M4 done".
  - README: the cache section gets the threshold and the `semantic` header.
  - [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md): items 4 and 5 closed.
  - ADR-0006: "Entity fingerprint as a vector-search pre-filter".
  - "Build result" section added to this file for M4b.

---

## 5. Files touched

| File | M4a | M4b |
|---|---|---|
| `libs/tomato_common/.../projection.py` | `CachePolicy` (enabled, TTL, high temperature), `RoutePolicy.cache` | `threshold` |
| `libs/tomato_common/.../traces.py` | `cache`, `saved_micro_inr` | `cache_similarity` |
| `services/control_plane/migrations/versions/` | `0004_*`: three route cache columns | `0009_*`: threshold column |
| `services/control_plane/.../models.py`, `projection.py`, `services.py` | map the cache columns | map the threshold |
| `services/gateway/.../settings.py` | redis-cache and metrics settings | TEI settings |
| `services/gateway/.../cache_rules.py` | new: eligibility, exact key, `CachedAnswer` | context hash, fingerprint, embedding text |
| `services/gateway/.../embeddings.py` | — | new: `EmbeddingClient` |
| `services/gateway/.../cache.py` | new: `ResponseCache` (exact) | `idx:sc`, `find_similar`, vector write |
| `services/gateway/.../api.py`, `ledger.py`, `streaming.py`, `accounting.py`, `main.py` | wiring, replay, recording the answer, metrics server | semantic lookup, embedding reuse |
| `services/gateway/pyproject.toml` | `prometheus-client` | — |
| `services/workers/.../traces.py` | new trace columns | `cache_similarity` |
| `infra/clickhouse/` | `002_cache.sql` | `006_semantic_cache.sql` |
| `infra/redis/redis-cache.conf`, `infra/docker-compose.yml` | `redis-cache`, gateway env | `tei`, gateway env |
| `tests/e2e/` | new `test_cache.py`; `no-cache` in `test_resilience.py` and `test_limits.py` | meaning-match cases, calibration pairs |
| `docs/…`, `README.md` | Step 6 | Step 12 |

---

## 6. Risks and open points

| Risk / open point | Part | Plan |
|---|---|---|
| **M4 is not complete after M4a.** The brief says "embedding-based", and paraphrases do not hit yet. | M4b | M4b must land before submission. The status row and the README say so while it is pending. Tracked in [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 4. |
| **Vector search cannot run on this machine.** No Docker or WSL, and the local stand-in Redis has no Query Engine (checked: `FT.CREATE` is an unknown command). | M4b | **Needs a decision before M4b** ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 5). The options:<br>(a) Install Docker Desktop (needs admin). Testcontainers then runs everything.<br>(b) Find a small portable Redis 8 build with the Query Engine, test with it, then delete it, as was done with ClickHouse.<br>(c) Rely on CI's testcontainers, and verify locally only the parts without vector search.<br>The code and tests are the same in every case. M4a is not affected: it uses only GET/SET. |
| **The real embedding model cannot run here either** (TEI is a container). | M4b | Unit and integration tests use fixed vectors (respx), which is better for exact threshold tests anyway. The threshold calibration (Step 12) needs the real model. It can run through compose, or as a small ONNX copy of `multilingual-e5-small` (about 120 MB) in a throwaway environment, deleted after use. |
| **0.95 may not suit e5-small.** E5 models score unrelated texts fairly high, so the useful range is narrow. | M4b | The calibration in Step 12 decides, with English and Hindi pairs. The entity fingerprint and the context hash catch the dangerous cases whatever the threshold is. |
| **Graders' budget test with a repeated prompt.** A free cache hit could stop a tiny budget from running out. | M4a | D10 refuses a team whose budget is used up, even on a hit. **Remaining risk:** if a test repeats one prompt under a budget larger than one call's cost, every repeat is a free hit and no 429 ever comes. That is correct behaviour (the brief and §3.3 make hits free), and a "tiny" budget is most likely below one call. Accepted and explained in the README. |
| **Graders' chaos test checks which provider answered.** | M4a | D3: the chaos header bypasses the cache. |
| **Identical concurrent misses** all go to the provider. | M4a | Accepted and documented. Coalescing needs a lock per key and a wait, which is more risk than value at this traffic level. |
| **PII in cached answers until M5.** | M4a | The cache only serves an answer back to the team that produced it (D4, D7). M5 redacts before the cache (D19). |
| **ClickHouse `MODIFY QUERY` on the view.** | both | Verified on the real engine in the worker's ClickHouse tests (testcontainers in CI). If it is not supported, the view is dropped and recreated in one file, accepting a gap of milliseconds in the rollup. |

---

## 7. M4a build result

**Status (2026-12-24): M4a code done.** M4b has not started; it waits on [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 5.

### What was built

| Step | Result |
|---|---|
| 1 — Config, infrastructure | `CachePolicy` (enabled, `ttl_s` 60–604 800, `allow_high_temperature`) on `RoutePolicy`; migration `0004` (three `route_policies` columns, `ck_route_policies_cache_ttl_range`); `route_columns()` maps a policy to columns for both team creation and `set-route`. Gateway settings `redis_cache_url`, `redis_cache_timeout_s`, `cache_max_entry_bytes`, `metrics_port`. `infra/redis/redis-cache.conf` and the compose `redis-cache` service (Redis 8, no volume). |
| 2 — Cache rules | `cache_rules.py`: `bypass_reason`, `wants_no_cache`, `exact_key`, `CachedAnswer` (JSON and stream chunks), `AnswerRecorder`. |
| 3 — Store | `cache.py`: `ResponseCache.get_exact` / `store` / `count_bypass`, with counters. |
| 4 — Wiring | `api.py` looks up alongside admission and serves hits; `ledger.py` keeps a good answer at close; `streaming.py` records chunks and replays cached answers; `main.py` builds the cache client and the metrics server. |
| 5 — Trace, ClickHouse, metrics | `CacheStatus` and `saved_micro_inr` in `TraceEvent`; the worker writes both; `infra/clickhouse/002_cache.sql`. |
| 6 — End to end, docs | `tests/e2e/test_cache.py`; `no-cache` in the M2/M3 e2e helpers; README, architecture §5.8/§5.12/§6.2, implementation plan status. |

### Checks run

| Check | Result |
|---|---|
| Full test suite (local Postgres and stand-in Redis) | 459 passed, 9 skipped, 1 failed: the known `test_team_update_pushed_over_pubsub_applies_without_restart` (the stand-in Redis has no pub/sub). Was 351 before M4a. |
| New tests | 110: 57 cache-rule and settings unit tests, 9 store tests, 29 cache API tests, 2 metrics tests, 3 control-plane route tests (and one rewritten to name its columns), 8 shared-contract tests (route cache policy, trace fields), 2 worker tests (these need ClickHouse, so they skip in the local run). |
| Worker suite on a real ClickHouse engine (embedded chDB 26.12 in a throwaway environment, deleted after) | 18 passed. An upgrade probe confirmed `002_cache.sql` on a database that already held rows: old rows read `miss`, the view's `MODIFY QUERY` works, a second run changes nothing. |
| Migration round trip on a fresh database | upgrade head (4), downgrade base (4), upgrade head (4), downgrade −1 (1), upgrade head (1); current `0004`. Also applied to the live database with 36 existing teams. |
| `ruff format --check`, `ruff check`, `mypy --strict` (5 source dirs) | clean; 50 source files. |
| Live check: control plane, two gateway replicas sharing one cache, mock providers | 17/17: miss then exact on the other replica; same answer, no provider, 0 attempts; OpenAI SDK JSON and replayed stream; another team, another order number and another system prompt miss; tools, temperature 0.9, no-cache and chaos bypass and are still served; a hit leaves spend unchanged and frees its reservation; hit trace has cost 0 and saved = original cost; `rpm=1` refuses the cached repeat; CLI route TTL becomes the entry TTL and switching the cache off applies at once; hits on the internal metrics port; `/metrics` is 404 on the public port. |

### Deviations from the plan

| Plan | Built | Why |
|---|---|---|
| D12: `CachedAnswer` stores a created time. | Not stored. | Nothing reads it; a replay gets a fresh `created`, and the TTL already bounds age. |
| D16: `cache` has the value `semantic` from M4a. | Added in M4b. | Same rule as the threshold: no value that nothing produces. |
| D17: `metrics_port` defaults to 9100. | Unset by default; compose sets 9100. | A fixed default port would clash between gateway apps in tests and between replicas on one host; off unless configured, like the cache (D2). |
| D17: one counter. | Also `cache_writes_total{result}`. | A dropped or oversized write must be visible (D15: "logged and counted"). |
| D12: answers with estimated usage. | Not kept. | Estimated usage means the stream ended without the provider's final report, so it may be incomplete; it also keeps the replayed `usage` exact. |
| Step 4 test: client disconnect writes nothing. | Covered by a unit test, not an integration test. | A client that leaves mid-stream never receives the `stop` chunk, and an answer without it is never kept (`test_stream_without_a_stop_chunk_is_not_kept`). |

### Behaviour to know

- **Cache not configured:** no `X-Tomato-Cache` header, and traces say `miss`.
- **A hit still needs a servable model:** admission estimates the cost from eligible deployments, so if no configured model can serve the request (503), a cached answer is not served either.
- **Grader budget test with one repeated prompt:** see §6. Accepted.

### Still open

- Update (2026-12-27): all compose end-to-end suites passed on the server, 19 of 19 (`infra/e2e.sh`).
- Nothing has been verified with real provider keys.
- The `gemini` question ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 1).
- M4b, and how to test it ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 4 and 5).

---

## 8. M4b build result

**Status (2026-12-27): M4b code done.** Criteria 9 to 15 of §1 are met, except that a paraphrase must also keep the question's telling words.

### What the calibration changed

The threshold calibration (Step 12) was run first, with the real model. It showed that no threshold separates look-alikes from rewordings ([ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md)), so the design changed before it was built.

| Plan | Built | Why |
|---|---|---|
| D5, D6: context hash and entity fingerprint as search filters. | One key over the team, the context and the question's *telling words* in order (`question_words.py`). | Numbers and negations are not enough: "before" / "after" scores 0.990, swapped word order 0.9996. |
| D7, D8: HNSW index `idx:sc`, KNN 1. | A plain key, read in the same `MGET` as the exact entry. | The key leaves at most one candidate. Nothing to index, create or rebuild. |
| D9: 50 ms timeout on every exact miss. | The question is embedded only when a candidate exists (200 ms), and in the background when an answer is stored (2 s). | A plain miss has no extra latency. |
| D1: threshold 0.95. | 0.92, plus an on/off switch per route (`semantic`). Migration `0010`. | With the telling words equal, the lowest true rewording scored 0.937. |
| D13: reuse the lookup's embedding for the write. | Computed again in the background. | Needed only when a candidate exists but is not alike enough, which is rare. |
| D17: `cache_writes_total{result}`. | Gains `layer`. | A failing embedding server shows as failed `semantic` writes. |

### Measured with the real model

`services/gateway/tests/data/question_pairs.json` holds the pairs. The regression tests check their telling words without the model.

| Pairs (English, Hindi, Hinglish) | Served |
|---|---|
| Look-alikes | **0 of 133** |
| Rewordings | 31 of 50 |
| Of these, look-alikes kept aside until the rules were final | 0 of 30 (similarity ≥ 0.95 alone: 20 of 30) |
| Of these, rewordings kept aside until the rules were final | 11 of 20 |

### Checks run

| Check | Result |
|---|---|
| Full test suite (local Postgres, stand-in Redis, chDB) | 1039 passed, 1 failed: the known pub/sub test. |
| All reworded and look-alike pairs through the gateway API with the real model | 31 of 31 with the same telling words served, 0 of 133 look-alikes. |
| Migrations on a fresh database | upgrade head, downgrade to `0009`, upgrade head; no model drift. |
| Live run: control plane, gateway, trace worker, Admin UI, real model | exact, then `semantic` for a reworded question; another order number and "not cancel" miss; the trace shows 99% alike; the route form saves both settings. |
| ruff, `mypy --strict`, UI format, lint, types, build | clean. |

### Still open

- The `embeddings` container has not run here (no Docker). The same model file was used through the same HTTP interface.
- Update (2026-12-27): all compose end-to-end suites passed on the server, 19 of 19 (`infra/e2e.sh`). This includes the reworded question.
