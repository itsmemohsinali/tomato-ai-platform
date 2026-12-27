# M5 — Guardrails: Build Plan

The detailed build plan for guardrails (Phase 4 of `02_IMPLEMENTATION_PLAN.md`, brief item M5). The design is in `01_ARCHITECTURE.md` §5.9 (guardrails), §4.1 (hot path), §5.17 (error codes) and §7 (security). This document turns it into concrete changes to the current code, in build order, with the tests that prove each step.

> **Brief:** PII redaction (phone, email, Aadhaar and PAN patterns) before the provider and in logs. A blocked-topics policy. JSON-schema output validation with one automatic repair retry.
>
> **Graded on (12 points):** redaction, policy, schema repair.
>
> **Hidden tests the brief hints at** (`00_PROBLEM_STATEMENT.md` §3): a prompt with a phone number, email, Aadhaar or PAN never reaches the provider ("repeat my phone number" must not echo it back); a `blocked_topics` prompt from a hook-created team is refused.

### M5 is built in two parts

**Decided (2026-12-24):** split into M5a and M5b, as below.

| Part | What it is | Needs | Testable on this machine |
|---|---|---|---|
| **M5a — Guardrails** | PII redaction before the provider, the cache, traces and logs; `block` mode; blocked topics by keyword and phrase; JSON-schema validation with one repair retry, streamed or not. | Nothing new: memory, Redis and the providers | Yes |
| **M5b — Topics by meaning** | A blocked topic is also caught when the prompt uses other words ("who should I vote for" for the topic `politics`). | The TEI embedding server. It reuses the embedding M4b computes for the cache | No: same blocker as M4b ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 5 and 7) |

The keyword layer already meets the brief ("a blocked-topics policy") and is the layer the architecture says works "the moment a team is created". The meaning layer is architecture §5.9 layer 2. It needs the same embedding call as the M4b cache, so building it with M4b means one TEI integration and one embedding per request, not two.

---

## 1. Goal and definition of done

**Goal:** no customer phone number, email, Aadhaar or PAN ever reaches a provider, the cache, a trace or a log line. A team's blocked topics are refused before any money is spent. A caller who asks for JSON gets JSON that matches their schema, or a clear 422.

**M5a is done when:**

1. **PII never reaches the provider.** For phone, email, Aadhaar and PAN, the body the provider receives (captured in tests) holds only placeholders such as `[PHONE_1]`. "Repeat my phone number 98765 43210" returns the placeholder, never the number.
2. **The patterns are precise.** Every case in §3.5 of the implementation plan passes:
   - phone variants are redacted, but `1234567890` and `ORD-9876543210` are not;
   - an Aadhaar with a bad Verhoeff checksum is not redacted;
   - a PAN with an invalid 4th character is not redacted;
   - Devanagari digits are handled;
   - running the redactor twice changes nothing.
3. **PII never reaches logs, traces or the cache.** The log output of every service and every trace row hold no raw PII. Traces hold counts by type, never values. Cache keys and entries are built from the redacted request.
4. **`block` mode works.** A route set to `block` refuses PII with `400 pii_detected`. The message names the types found, never the values.
5. **Blocked topics are enforced at once.** A topic set by the hook is enforced on the very next request: `400 blocked_topic`, no provider call, no RPM slot used, no money reserved. Unrelated text is not blocked ("start" is not the topic "art").
6. **Schema validation and repair work.**
   - A valid answer is returned unchanged, with no repair call.
   - An invalid answer gets **exactly one** repair call; a valid repair is returned with `X-Tomato-Schema: repaired`.
   - Invalid twice gives `422 schema_validation_failed`, listing the errors.
   - Plain text instead of JSON is repaired too.
   - Each schema is compiled once, then reused.
   - All of this works for streaming callers too.
7. **The repair call is billed and traced.** It is billed as a second attempt of the same request, and the trace shows both calls.
8. **Guardrails are visible.** Traces carry the guardrail fields; the ClickHouse per-minute rollup counts PII redactions, blocked requests and schema repairs; Prometheus counters exist.
9. **Nothing that works today breaks.** Every existing test still passes. `ruff format --check`, `ruff check` and `mypy --strict` are green.

**M5b is done when** a paraphrase of a blocked topic is refused, an unrelated question is not, and a TEI outage leaves the keyword layer working. Detailed with M4b.

---

## 2. Starting point (what M1–M4a already give us)

| Already built | Where |
|---|---|
| The hook accepts `blocked_topics` and stores them in the `blocked_topics` table (trimmed, de-duplicated) | control plane `api.py`, `services.py`, `repositories.py` |
| Route policy projected in the team config and read from memory; `set-route` takes the whole `RoutePolicy` as JSON | `tomato_common.projection`, control plane `cli.py` |
| `response_format` is a known output-shaping field: routed only to providers that honour it (OpenAI-compatible), else `400 unsupported_parameter` | `schemas.py`, `routing.py`, `providers/anthropic.py` |
| The attempt runner (retries, fallback, deadline), and the ledger that bills and traces every request once | `attempts.py`, `ledger.py` |
| Stream replay of a stored answer as valid SSE | `streaming.replay_answer`, `cache_rules.CachedAnswer` |
| One structlog setup shared by every service | `tomato_common.logging` |
| Prometheus on the gateway's internal port | `cache.py`, `main.py` |

| Missing | Part |
|---|---|
| Any PII redaction (nothing redacts today: the brief's "phone numbers leak into logs" is still true) | M5a |
| Blocked topics in the team config (stored in Postgres, never projected, so never enforced) | M5a |
| Guardrail settings per route (`pii_mode`, `schema_repair`) | M5a |
| JSON-schema validation, the repair call, the 422 | M5a |
| Billing more than one provider call per request (the ledger has one meter) | M5a |
| Guardrail trace fields, rollup counts, metrics | M5a |
| Meaning-based topic detection | M5b |

---

## 3. Design decisions

Decisions already fixed by the architecture are not repeated here. These are the ones it leaves open, settled for implementation.

| # | Part | Decision | Why |
|---|---|---|---|
| D1 | M5a | **Order on the hot path:**<br>1. Parse the body, resolve the route, cap output tokens (as today).<br>2. **Input guardrails, all in memory:** redact PII (or refuse in `block` mode), then check blocked topics.<br>3. Cache eligibility and exact key, **over the redacted request**.<br>4. Admission + cache lookup, routing and the provider call (as today).<br>5. **Output guardrail:** schema validation and repair, before anything is sent.<br>A guardrail refusal happens before admission, so it uses no RPM slot and reserves nothing. It is still traced. | Architecture §4.1 step 6 and §5.9 ("before cache lookup, provider call, trace, or log"). Refusing before admission follows the M3 rule that a refused request writes nothing. |
| D2 | M5a | **The redactor** lives in `tomato_common.pii` (used by the gateway and by every service's log setup). `PiiRedactor` holds one compiled regex with a named group per type, a single O(n) pass:<br>• **Phone (India):** optional `+91`, `91` or `0`, then `[6-9]` and 9 more digits, with single spaces or hyphens allowed between groups. It must not touch a letter, digit or hyphen on either side, so `ORD-9876543210` and longer digit runs are left alone.<br>• **Email:** RFC-5322-lite (letters, digits, `.`, `_`, `%`, `+`, `-` before `@`; subdomains after).<br>• **Aadhaar:** 12 digits, first digit 2–9, optional space or hyphen every 4 digits, and the **Verhoeff checksum must pass**.<br>• **PAN:** `[A-Z]{3}[PCHFATBLJG][A-Z]\d{4}[A-Z]`, matched case-insensitively, whole word only.<br>Aadhaar is tried before phone, so a 12-digit Aadhaar is never read as a phone number. **Devanagari digits** (`०–९`) are mapped to `0–9` for matching only. The mapping is one character to one character, so match positions stay exact and the original text is replaced. | Architecture §5.9 table. One pass, compiled once (guidelines §10.1). The checksum and the holder-type letter remove most false positives. Devanagari digits cost one `str.translate` and cover part of the Hindi bonus. |
| D3 | M5a | **What is redacted:** every free-text field that is forwarded:<br>• message content of every role (system, developer, user, assistant, tool), both plain strings and text parts;<br>• tool-call `arguments` in earlier assistant turns;<br>• the `user` field and string values inside `metadata`, if a caller passes them.<br>Not redacted: tool definitions (written by the team, not by its customers) and image parts. | Customer data arrives in user turns, but also in tool results (the refund agent's order lookups), in earlier assistant turns that echoed it, and in OpenAI's `user` field (often an email). |
| D4 | M5a | **Placeholders:** typed and numbered by first appearance across the whole request: `[PHONE_1]`, `[EMAIL_1]`, `[AADHAAR_1]`, `[PAN_1]`.<br>• The same value gets the same placeholder, after normalising: digits only for phone and Aadhaar (so `98765 43210` and `+91-9876543210` are one number), lower case for email, upper case for PAN.<br>• Numbering is deterministic: the same conversation gives the same placeholders on every turn.<br>• **Placeholders are never turned back into values** in the answer.<br>• Redaction is idempotent: placeholders do not match any pattern. | Architecture §5.9. Never restoring is what makes "repeat my phone number" safe: the model never saw the number, and the gateway never puts it back. Restoring would also let a prompt that tricks the model into printing `[PHONE_2]` pull out another customer's value. Stable numbering keeps cache keys stable across turns. |
| D5 | M5a | **Route setting `guardrails.pii_mode`:** `redact` (default) or `block`.<br>`block` refuses with `400 pii_detected`, e.g. "This request contains personal data (phone, email). Remove it or use a route in redact mode." Types only, never values. | Architecture §5.4 and §5.17. Some routes must not send personal data at all, not even redacted. |
| D6 | M5a | **Logs:** `configure_logging` gains a `redact_pii` processor, placed after `format_exc_info` and before the renderer. It runs the redactor over every string value of the event, nested values included, so exception text and provider error messages are covered. This applies in every service.<br>Each log event gets its own numbering. | Architecture §5.9 "defence in depth for logs". A provider's 400 message can quote the prompt; this catches it even if a later change logs something it should not. |
| D7 | M5a | **Cache: the key covers only the redacted request.** No entity fingerprint of the raw values goes into the exact key.<br>This **revises M4 D19.** The provider only ever sees the placeholders, so its answer depends on the redacted request alone. "Call 98765 43210" and "call 91234 56789" both reach the provider as "call [PHONE_1]", get the same answer, and may share it. A hash of the raw values in the key would only put brute-forceable phone numbers into Redis key names.<br>For M4b, placeholders count as "hard tokens" in the entity fingerprint (M4 D6). | No wrong answer is possible: a cached answer can only mention `[PHONE_1]`, never a number. It keeps PII and PII hashes out of `redis-cache`. |
| D8 | M5a | **Blocked topics reach the gateway:** `TeamConfig.blocked_topics: tuple[str, ...]` (default empty, so old Redis JSON stays readable).<br>• Every place that builds a team's config loads them: team creation, `set-route`, `set-budget`, `set-key-rpm` and `project-all`. Otherwise a later `set-route` would silently wipe the topics from the gateway.<br>• New CLI command: `tomato-control set-blocked-topics TEAM_ID --topic X [--topic Y …]` (replaces the list; no `--topic` clears it). It bumps the team version and republishes.<br>• HTTP admin endpoints come with the admin API (Phase 6). | Today the topics are stored but never projected, so nothing enforces them. One projected tuple keeps the hot path memory-only. |
| D9 | M5a | **Topic matching (keyword layer):**<br>• **Text normalisation**, applied to topics and requests alike: NFKC, case-fold, Devanagari digits to ASCII, every non-letter/non-digit to a space, runs of spaces collapsed.<br>• **Whole words and phrases:** an Aho–Corasick automaton (`pyahocorasick`) holds each topic padded with spaces, and is run over the padded text. "art" does not match "start"; "crypto trading" matches as a phrase.<br>• **Simple plurals:** each topic is also added with `s` / `es`.<br>• **What is checked:** the text of **user** messages only.<br>• **Building the automaton:** once per team config version, kept in a bounded LRU (`maxsize` 1 024) keyed by `(team_id, version)`. | Architecture §5.9 layer 1: O(text length), whatever the number of topics.<br>• *User messages only:* a team's own system prompt often names what it forbids ("Never discuss politics"); checking it would block every request of that team.<br>• *Plurals:* catch "elections" for "election" at no cost. |
| D10 | M5a | **Refusal:** `400 blocked_topic`, e.g. "This request is about a topic your team has blocked: politics." The topic is the team's own setting, so naming it leaks nothing. The trace records `blocked_topic`. The request is refused before the cache, so a cached answer is never served for a newly blocked topic. | Architecture §5.17 code catalogue. A clear refusal is what the hidden test checks. |
| D11 | M5b | **Topics by meaning:**<br>• When topics change, the control plane embeds each topic with TEI and projects the vectors in the team config.<br>• The gateway compares them with the embedding of the last user message, which the M4b cache computes anyway. One embedding serves both.<br>• Default threshold 0.85, with a NumPy dot product.<br>• If TEI is down, the keyword layer still applies.<br>LLM-generated paraphrase exemplars (architecture §5.9) need a worker job, so they come with Phase 6. Planned in detail with M4b. | Keeps the embedding off the gateway's startup and config path, and keeps one embedding call per request. |
| D12 | M5a | **When the output is validated:**<br>• `response_format: {"type": "json_schema", "json_schema": {"schema": …}}` → valid JSON that matches the schema.<br>• `{"type": "json_object"}` → valid JSON whose top level is an object.<br>**The schema itself:**<br>• It is checked with `check_schema` when the request arrives. A broken schema is `400 invalid_request` (`param: response_format`) before any provider call.<br>• Validators are Draft 2020-12, compiled once and kept in an LRU keyed by the SHA-256 of the canonical schema (`maxsize` 256).<br>• Remote `$ref` is never fetched. | Architecture §5.9 steps 1–2. A schema error is the caller's mistake and must not cost a provider call. Compiling is the expensive part, so it happens once per schema. Fetching URLs from a client-supplied schema would be SSRF (architecture §7). |
| D13 | M5a | **What is validated:** the final answer's text, when it has no tool calls. (A tool call is not the final answer, so it is passed through as today.)<br>One surrounding Markdown code fence (```` ```json … ``` ````) is removed before parsing, and the clean JSON is what the caller receives. | Models often wrap JSON in a fence. Removing it is safe and saves a paid repair call for an answer that is already right. |
| D14 | M5a | **The repair call:**<br>• **Exactly one.** Messages: the original messages + the invalid answer as an assistant turn + one user turn: "Your previous reply did not match the required JSON schema. Errors: … Reply with only the corrected JSON." It lists up to 10 errors (JSON path + message). Temperature 0.<br>• **Who answers:** the deployment that produced the invalid answer goes first, then the route's other candidates, through the normal attempt runner: retries, fallback, breaker and chaos all apply. It runs inside the request's remaining total deadline.<br>• **Billing:** the repair is a second attempt of the same request. The ledger keeps one meter per provider call and charges their sum. The `usage` returned to the caller is the sum of both calls.<br>• **Headers and trace:** `X-Tomato-Schema: valid` or `repaired`; trace `schema` = `valid` / `repaired` / `failed`.<br>• **Route setting `guardrails.schema_repair`** (default `true`). With it off, an invalid answer is a 422 at once. | Architecture §5.9 steps 3–4 and §5.7 ("the repair retry is billed and traced as a second attempt"). The same model usually fixes its own output best. Returning the summed usage keeps "usage matches what the provider billed". |
| D15 | M5a | **When repair fails:**<br>• The repair answer is still invalid → `422 schema_validation_failed`, listing up to 5 errors (path + message).<br>• The repair call cannot be made (every provider down, deadline used up) → also `422`. The answer we have is known to be invalid, and the message says the repair could not run.<br>Both are billed for the calls that used tokens. | Architecture §5.9 step 4 and §5.17. The caller learns exactly what is wrong. |
| D16 | M5a | **Streaming with a schema:**<br>• The gateway must see the whole answer before it can validate, so it calls the provider **without** streaming.<br>• It validates and repairs if needed, then replays the result as SSE with the M4a `replay_answer`. That replay is extended to replay tool calls too.<br>• The client receives nothing until the answer is validated.<br>• The per-attempt timeout applies instead of the time-to-first-token timeout. | Architecture §5.9 step 5 ("validated at the end; a repaired result is streamed as a replay"). A non-streamed provider call is simpler and cheaper than buffering a stream. Replaying uses code that already exists. The lost incremental output is the stated trade-off. |
| D17 | M5a | **Anthropic can now serve JSON requests.**<br>• The Anthropic adapter stops refusing `response_format` of type `json_schema` and `json_object`.<br>• Instead it adds one system instruction: "Reply with only a JSON value that matches this JSON schema: …" (or "…only a JSON object").<br>• The gateway's validation and repair guarantee the result.<br>• Other output-shaping fields (`logprobs`, `logit_bias`, …) are still refused. | Architecture §5.3: "or that we can enforce via repair". Without it a JSON request has a single provider, and the chaos test on `openai` would fail it. With validation in place, the instruction plus repair is as safe as native structured output. |
| D18 | M5a | **Budget estimate:** a request with schema validation and repair on reserves for **two** calls (twice the single-call estimate). | A strict budget must cover the worst case it allows; the repair call is part of that worst case (M3 D7: a fallback must never cost more than was reserved). |
| D19 | M5a | **Trace and rollup:**<br>• `TraceEvent` gains `pii_counts` (type → count; values never stored), `blocked_topic` (empty when none) and `schema` (empty, `valid`, `repaired` or `failed`), all defaulted, so older events stay readable.<br>• `infra/clickhouse/003_guardrails.sql` adds the columns to `traces` (`pii_counts Map(LowCardinality(String), UInt32)`). It adds `pii_requests`, `blocked_requests`, `schema_repaired` and `schema_failed` to `traces_minute`, and updates the view with `MODIFY QUERY`, as `002` did.<br>• Every statement is idempotent. | Architecture §5.12 lists `guardrails` in the trace record. Counts, never values, so a trace can never leak PII. |
| D20 | M5a | **Metrics:** `pii_redactions_total{team,type}`, `topic_blocks_total{team}` and `schema_checks_total{team,result}` (`valid`/`repaired`/`failed`). Same internal port as the cache counters. | "A new feature is not done without its metric" (guidelines §16). Bounded labels: 40 teams × 4 types / 3 results. |
| D21 | M5a | **Numbering of new files:**<br>• M5a takes Alembic migration `0005` (two `route_policies` columns: `pii_mode` with a `CHECK`, `schema_repair`) and ClickHouse `003`.<br>• M4b's planned `0005` and `003_semantic_cache.sql` become `0006` and `004`.<br>• M4_PLAN.md is updated in Step 1. | Migrations are linear; whichever part lands first takes the next number. M5a is ready to build now and M4b is blocked. |

**Out of scope** (documented, not built):
- Redacting the answer sent to the client. The provider never saw the values, so it cannot return them; a phone number the model writes on its own is not customer data from the request.
- Allow-list patterns per route (architecture §5.9 "known limitation"). Order IDs in the mock data carry an `ORD-` prefix and are already not matched.
- Hindi context words ("मोबाइल नंबर", "आधार"). This is a bonus item; Devanagari digits are handled now.
- Content capture in traces (redacted prompts and answers). It comes with the dashboard (Phase 7); M5a stores counts only.
- Caching JSON-schema answers. They stay bypassed, as in M4a.

---

## 4. Build steps

Each step ends green (format, lint, types, tests) before the next starts.

## M5a — Guardrails

### Step 1 — Config, dependencies

- **`tomato_common.projection`:** `GuardrailPolicy` (frozen: `pii_mode` `redact` | `block`, `schema_repair: bool = True`) as `RoutePolicy.guardrails`; `TeamConfig.blocked_topics`. Both defaulted, so old JSON stays readable.
- **Control plane:**
  - Migration `0005`: `route_policies.pii_mode` (`CHECK` in `redact`, `block`) and `schema_repair`, with defaults; reversible.
  - `route_columns()` and `route_policy()` map the new fields.
  - Every config build loads the topics (D8); repository method `blocked_topics_for(team_id)`; service + CLI `set-blocked-topics`.
- **Gateway dependencies:** `jsonschema`, `pyahocorasick`. Check first that a wheel exists for Python 3.13 on Windows and Linux (see §6).
- **Docs:** renumber M4b's migration and ClickHouse file in M4_PLAN.md (D21).

**Tests:**
- `GuardrailPolicy` defaults and allowed values; old team JSON without `guardrails` or `blocked_topics` is still read.
- The DB rejects an unknown `pii_mode`.
- A hook team's topics appear in its projected config.
- `set-route`, `set-budget` and `set-key-rpm` keep the topics.
- `set-blocked-topics` replaces the list, then clears it; each change bumps the version.
- Migration round trip: upgrade, then downgrade, then upgrade.

### Step 2 — PII redactor and log processor

- **New `tomato_common/pii.py`:** `PiiRedactor` (D2, D4), `verhoeff_is_valid`, `redact_request_fields` helpers used by the gateway (D3), and `PiiType`.
- **`tomato_common/logging.py`:** the `redact_pii` processor (D6).

**Tests** (unit, with hypothesis for the property tests):
- Every §3.5 case:
  - phones `9876543210`, `+91 98765 43210`, `+91-98765-43210`, `09876543210` and `91 9876543210` are redacted;
  - `1234567890` and `ORD-9876543210` are not.
- Aadhaar:
  - valid with spaces, with hyphens and with neither → redacted;
  - one digit changed (checksum fails) → untouched;
  - a 12-digit Aadhaar is not also read as a phone number.
- PAN:
  - valid (upper and lower case) → redacted;
  - an invalid 4th letter → untouched;
  - inside a longer word → untouched.
- Email: plus-addressing and subdomains are redacted.
- Placeholders:
  - the same value twice (even written differently) gets the same placeholder;
  - two values get `_1` and `_2`;
  - numbering is stable across calls.
- Devanagari digits `९८७६५४३२१०` are redacted, and the replaced span is the original text.
- Properties:
  - idempotent: redacting twice gives the same text;
  - any generated valid phone or Aadhaar in random text is always redacted;
  - text without digits or `@` is unchanged.
- Request fields:
  - system, user, assistant and tool messages;
  - text parts;
  - tool-call arguments (still valid JSON after redaction);
  - `user` and `metadata`;
  - image parts are untouched.
- Log processor:
  - a log event with a phone in a message, a nested dict and an exception text renders with placeholders only.

### Step 3 — Topic matcher

- **New gateway `topics.py`:** `normalise_text`, `TopicMatcher` (automaton, `match(texts) -> str | None`), and the cached builder keyed by `(team_id, version)` (D9).

**Tests:**
- An exact topic, a different case, a plural and a multi-word phrase are matched.
- Punctuation between words is matched ("crypto-trading" for "crypto trading").
- Not matched: "start" for "art", "Scunthorpe"-style substrings, and the topic appearing only in the system prompt.
- Hindi topic text, and Devanagari digits in topics.
- No topics → nothing matched and no automaton built.
- A new config version rebuilds; the same version reuses the automaton.
- The LRU stays bounded.

### Step 4 — Schema validation and repair rules

- **New gateway `schema_guard.py`:**
  - `OutputRequirement` from `response_format`; `None` when the request asks for no JSON (D12).
  - The validator cache.
  - `check_output(text) -> SchemaCheck` (valid, clean JSON or errors), which removes the code fence (D13).
  - `repair_request(request, invalid_text, errors)` (D14).

**Tests:**
- Requirements:
  - `json_schema` and `json_object` are recognised; `text` or absent → no requirement;
  - a broken schema → 400 `invalid_request` with `param: response_format`;
  - a remote `$ref` is not fetched.
- Checking:
  - valid → valid, no change;
  - wrong type, a missing required field and an extra property under `additionalProperties: false` each give errors with their JSON path;
  - non-JSON text and a top-level array for `json_object` are invalid;
  - a fenced valid JSON is valid and returned without the fence.
- The cache:
  - the same schema in another key order is compiled once;
  - the LRU stays bounded.
- The repair request:
  - it holds the original messages, the invalid answer and the error list (capped at 10);
  - it sets temperature 0;
  - it keeps `response_format`.

### Step 5 — Wiring into the request

- **`api.py`:**
  - The guardrail step (D1): redact, or refuse with `pii_detected`; then the topic check (`blocked_topic`). Both happen before the cache key and admission.
  - The output step: on a JSON request, validate and repair; a JSON request with `stream: true` takes the non-stream provider path plus replay (D16).
- **`attempts.py`:** a `repair` attempt label; the repair runs with the served deployment first and the remaining deadline (D14).
- **`ledger.py`:**
  - one meter per provider call, charging the sum (D14);
  - the guardrail fields for the trace (D19).
- **`accounting.py`:** the two-call estimate (D18).
- **`streaming.replay_answer`:** replays tool calls (D16).
- **`providers/anthropic.py`:** the JSON instruction instead of refusing (D17).
- **New errors:** `PiiDetectedError` (400), `BlockedTopicError` (400), `SchemaValidationFailedError` (422).

**Tests** (integration: respx for providers, real Redis):
- PII:
  - the provider body captured by respx has placeholders only, for all four types, streamed and not;
  - "repeat my phone number" with an echoing provider returns `[PHONE_1]`;
  - `block` mode → 400 `pii_detected`, no provider call, no RPM slot used;
  - two requests that differ only in the phone number share one cache entry, and the answer holds the placeholder (D7).
- Topics:
  - a hook-style team with `blocked_topics` → 400 `blocked_topic` on the first request: no provider call, no reservation, traced;
  - an unrelated request passes;
  - a topic added with `set-blocked-topics` applies on the next request;
  - a cached answer is not served once its topic is blocked.
- Schema:
  - valid first time → one provider call, `X-Tomato-Schema: valid`;
  - invalid then valid → two calls, `repaired`, cost = the sum, `usage` = the sum, two attempts in the trace;
  - invalid twice → 422 with errors; both calls billed;
  - repair with every provider failing → 422;
  - `schema_repair: false` → 422 without a second call;
  - streamed: a valid SSE replay of the validated (or repaired) JSON that the OpenAI SDK parses, with `include_usage` honoured;
  - a JSON request routed to Anthropic: the system instruction is sent, and the answer is validated;
  - chaos on `openai` → a JSON request served by Anthropic;
  - a strict budget that fits one call but not two refuses a JSON request.
- Unchanged behaviour:
  - All M1–M4a suites pass with no change.

### Step 6 — Trace, ClickHouse, metrics

- **`tomato_common.traces`:** `pii_counts`, `blocked_topic`, `schema` (D19); worker `TRACE_COLUMNS` updated.
- **`infra/clickhouse/003_guardrails.sql`** (D19).
- **Prometheus counters** (D20).

**Tests:**
- Trace:
  - a redacted request carries its counts by type;
  - a blocked request carries its topic;
  - a repaired request has `schema=repaired`;
  - an old event without the fields still decodes.
- Worker (real ClickHouse):
  - rows carry the new columns;
  - the rollup counts equal the raw counts;
  - the schema files apply twice without error.
- Metrics: each counter increments with the right labels.

### Step 7 — End to end, docs

- **Mock provider:**
  - Echo mode returns the last user message, so e2e tests can see what the provider received.
  - Two markers in the prompt: `[mock:json-bad-once]` (invalid JSON first, valid once the conversation holds an assistant turn) and `[mock:json-bad-always]`.
- **`tests/e2e/test_guardrails.py`**, run against compose:
  - A hook team: the phone, email, Aadhaar and PAN echo tests.
  - A hook team with `blocked_topics` gets a refusal on its first request.
  - Repair once; invalid twice gives 422.
  - No raw PII in the gateway's log output or in ClickHouse rows.
- **Live verification** (scratch environment, as in M1–M4a): two gateway replicas, the control plane, mock providers; every point of §1 checked against running services, including the log output.
- **Docs:**
  - `01_ARCHITECTURE.md` §5.9: D1, D3, D4 (never restored), D9, D12–D17; §5.8: D7 replaces the fingerprint note; §5.12 and §6.2: the new trace and rollup fields.
  - `02_IMPLEMENTATION_PLAN.md` status row.
  - README: a guardrails section with the modes, error codes, headers and CLI.
  - ADR-0007: "PII placeholders are never restored" (ADR-0006 stays reserved for M4b).
  - "Build result" section added to this file.

## M5b — Topics by meaning

Built together with M4b, after [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 5 is settled. Planned in detail then (D11):
- the control plane embeds topics when they change;
- the vectors are projected in the team config;
- the gateway compares them with the M4b embedding of the last user message;
- the threshold is calibrated with English and Hindi pairs, and a TEI outage falls back to keywords.

**Result (2026-12-27): measured, not built.** The real model (`multilingual-e5-small`) was tested before writing any code.

- Similarity to the topic alone does not work: with the limit set on known topics, new topics caught 9 of 18 and refused 4 of 19 normal questions.
- The best method compares the question with the topic *and* with everyday subjects (orders, support, cooking, payments), and refuses it when the topic is clearly closer. The limit was fixed on 8 topics, then used once on 8 other topics and new questions:

| Unseen topics and questions | Result |
|---|---|
| Reworded blocked questions caught | 20 of 29 |
| Normal questions refused for at least one of the 8 topics | 4 of 40 |

"Do you sell non alcoholic drinks?" was refused for `alcohol` with a higher score than most real matches, and "Is the item in stock?" for `stock market tips`. No limit separates these. Refusing a customer's normal question is worse than missing a reworded topic, so only the keyword layer is used.

---

## 5. Files touched

| File | M5a |
|---|---|
| `libs/tomato_common/.../pii.py` | new: `PiiRedactor`, Verhoeff, request-field redaction |
| `libs/tomato_common/.../logging.py` | `redact_pii` processor |
| `libs/tomato_common/.../projection.py` | `GuardrailPolicy`, `RoutePolicy.guardrails`, `TeamConfig.blocked_topics` |
| `libs/tomato_common/.../traces.py` | `pii_counts`, `blocked_topic`, `schema` |
| `services/control_plane/migrations/versions/` | `0005_*`: `pii_mode`, `schema_repair` |
| `services/control_plane/.../models.py`, `repositories.py`, `projection.py`, `services.py`, `cli.py` | map the columns, load topics for every config build, `set-blocked-topics` |
| `services/gateway/.../topics.py` | new: normalisation, `TopicMatcher` |
| `services/gateway/.../schema_guard.py` | new: requirement, validator cache, check, repair request |
| `services/gateway/.../api.py`, `attempts.py`, `ledger.py`, `accounting.py`, `streaming.py`, `errors.py` | wiring, repair attempt, one meter per call, two-call estimate, tool-call replay, new errors |
| `services/gateway/.../providers/anthropic.py` | JSON instruction instead of refusal |
| `services/gateway/pyproject.toml` | `jsonschema`, `pyahocorasick` |
| `services/workers/.../traces.py` | new trace columns |
| `services/mock_provider/...` | echo mode, JSON markers |
| `infra/clickhouse/` | `003_guardrails.sql` |
| `tests/e2e/` | new `test_guardrails.py` |
| `docs/…`, `README.md` | Step 7; M4_PLAN numbering (Step 1) |

---

## 6. Risks and open points

| Risk / open point | Part | Plan |
|---|---|---|
| **The graders' topic prompt may not contain the topic word** ("who should I vote for" for `politics`). | M5b | The keyword layer catches the topic word, its plural and phrases. Paraphrases need M5b, which waits on the same test setup as M4b ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 5 and 7). Both should land before submission. |
| **A 10-digit ID starting with 6–9 looks like a phone number.** | M5a | Boundaries leave prefixed IDs (`ORD-…`) alone; the mock data uses that prefix. Documented as a known limitation in the README; allow-lists per route are out of scope. |
| **Redaction removes data a team truly needs** (an agent that must text the customer). | M5a | By design: the brief asks for redaction before the provider. Such a flow keeps the number in its own tool code (the refund agent works by customer id), and `block` mode exists for routes that must not see personal data at all. |
| **A client-supplied JSON schema can hold a slow regex (`pattern`).** | M5a | The schema comes from the team's own request and the answer size is bounded by the output cap, so the worst case slows only that request. Documented. `format` checks stay off, and remote `$ref` is never fetched. |
| **The repair doubles the cost of a bad answer.** | M5a | Reserved up front (D18), billed and visible in the trace and the rollup (`schema_repaired`), and can be switched off per route. |
| **JSON from Anthropic through an instruction is less reliable than native structured output.** | M5a | Validation and one repair catch it; if it still fails, the caller gets a clear 422. OpenAI-compatible deployments keep native structured output. |
| **A streamed JSON request no longer streams word by word.** | M5a | Stated in the architecture (§5.9 step 5) and the README: validation needs the whole answer first. |
| **`pyahocorasick` may lack a wheel** for Python 3.13 on some platforms. | M5a | Checked in Step 1. Fallback: one compiled regex alternation of the escaped topics with the same space padding. Same behaviour, fine for up to 100 topics per team (the hook's limit). |
| **Placeholders change what the model sees** ("call [PHONE_1]"). | M5a | Typed placeholders keep the meaning ("a phone number"), so answers stay useful; the brief prefers safety here. |
| **Not verified with real provider keys**, as in M1–M4a. | all | Mock providers and respx; real keys before submission ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) item 6). |

---

## 7. M5a build result

**Status (2026-12-24): M5a code done.** M5b (topics by meaning) is built with M4b and waits on [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 5 and 7.

### What was built

| Step | Result |
|---|---|
| 1 — Config, dependencies | `PiiMode`, `GuardrailPolicy` (`pii_mode`, `schema_repair`) on `RoutePolicy`; `TeamConfig.blocked_topics`. Migration `0005` (two `route_policies` columns, `ck_route_policies_pii_mode`). Blocked topics loaded by every team-publishing path and sorted once in the projection; CLI `set-blocked-topics` with limits (100 topics, 200 characters). Gateway dependencies `jsonschema` and `pyahocorasick` (stubs: `types-jsonschema`; `ahocorasick` has none and is ignored by mypy). M4b renumbered to `0006` / `004`. |
| 2 — PII redactor, log processor | `tomato_common.pii` (`PiiRedactor`, Verhoeff, Devanagari digits); `redact_pii` structlog processor in every service. |
| 3 — Topic matcher | `topics.py`: normalisation, whole-word Aho–Corasick with plurals, user messages only. |
| 4 — Schema rules | `schema_guard.py`: requirement from `response_format`, schema check on arrival (broken schema or remote `$ref` → 400), cached validators, fence stripping, error list, repair request. |
| 5 — Wiring | `api.py`: input guardrails before the cache key and admission; checked JSON path with one repair; 422s; summed `usage`; `X-Tomato-Schema`; streamed JSON replayed. `ledger.py`: one meter per provider call, charged as the sum; guardrail trace fields. `attempts.py`: one shared total deadline and a per-run attempt budget, so a repair runs within what is left. `accounting.py`: `Estimate.times`, `combine_metered`, `sum_usage`. `cache_rules.completion_chunks` replays tool calls and tolerates a missing `id`/`created`. Anthropic adapter: JSON by system instruction. Routing names only the fields that block a provider. |
| 6 — Trace, ClickHouse, metrics | `pii_counts`, `blocked_topic`, `schema_result` in `TraceEvent` and the worker; `infra/clickhouse/003_guardrails.sql`; three counters. |
| 7 — End to end, docs | Mock provider markers (`[mock:echo]`, `[mock:json-bad-once]`, `[mock:json-bad-always]`, JSON answers for JSON requests); `tests/e2e/test_guardrails.py`; README, architecture §4.1/§5.8/§5.9/§5.12/§6.2, ADR-0007, implementation plan status. |

### Checks run

| Check | Result |
|---|---|
| Full test suite (local Postgres and stand-in Redis) | 581 passed, 10 skipped, 1 failed: the known `test_team_update_pushed_over_pubsub_applies_without_restart` (the stand-in Redis has no pub/sub). Was 459 before M5a. |
| New tests | 41 PII and log-processor tests; 40 gateway guardrail unit tests; 18 guardrail API tests (redaction streamed and not, echo, block mode with no RPM slot used, shared cache entry, topics refused before cost and after a config change, valid / repaired / failed / repair impossible / repair off / broken schema, streamed replay through the OpenAI SDK, Anthropic, strict budget, counters); 3 accounting and replay unit tests; routing, Anthropic translation, projection, control-plane route and blocked-topic tests; 4 mock-provider tests; 1 worker test. One existing cache test now gives its JSON case a JSON answer, since JSON answers are checked. |
| Worker suite on a real ClickHouse engine (embedded chDB 26.12 in a throwaway environment, deleted after) | 19 passed, including `003_guardrails.sql` applied twice. The new rollup test was checked by breaking the view on purpose twice (wrong field for `schema_failed`, then for `pii_requests`); it failed both times. |
| Migration round trip on a fresh database | upgrade head (5), downgrade base (5), upgrade head (5), downgrade −1 (1), upgrade head (1); current `0005`. Applied to the live database with its existing teams. |
| `ruff format --check`, `ruff check`, `mypy --strict` (5 source dirs) | clean; 54 source files. |
| Live check: control plane, two gateway replicas, mock providers | 17/17: the provider saw placeholders only (echo), streamed too; the trace holds counts, not values; blocked topic 400 and an unrelated request passes; CLI saves and publishes topics; valid JSON in one call; broken JSON repaired with exactly one extra call, two attempts and summed usage in the trace; still broken → 422; the OpenAI SDK parses the replayed repaired stream with usage; Anthropic follows the JSON instruction under chaos on OpenAI; broken schema refused before any call; the three counters on the internal port; **no phone number or email in any service log**. |

### Deviations from the plan

| Plan | Built | Why |
|---|---|---|
| D9: the topic automaton is cached by `(team_id, version)`. | Cached by the topic tuple itself. | The automaton depends only on the topics. A new team version that does not change them (a budget change) reuses it, and teams with the same list share one. |
| D14 / Step 5: a `repair` label on the attempt. | No per-attempt label. | ClickHouse `attempts` is a fixed tuple array; the trace's `schema_result = repaired` with two succeeded attempts already says it. |
| D3: request-field redaction in `tomato_common`. | In the gateway (`guardrails.py`); the redactor itself is in `tomato_common`. | Walking the request needs the gateway's request types; only the gateway does it. |
| D19: trace field `schema`. | `schema_result`. | `schema` shadows a Pydantic `BaseModel` attribute. |
| Step 5 test: a topic added with `set-blocked-topics` applies on the next request. | Integration test publishes the new team version and starts a gateway on it; the live check confirms the CLI publishes it. | Pushing the change to a running gateway goes over pub/sub, which the stand-in Redis cannot do (the known failing test); that path is unchanged since M1. |

### Behaviour to know

- **"Repeat my phone number"** returns `[PHONE_1]`. By design (ADR-0007).
- **A JSON request with `stream: true`** gets nothing until the answer is checked, then the whole answer replayed at once.
- **A JSON request is never cached** (M4a eligibility, unchanged), so every one is checked.
- **A bare 10-digit number starting with 6–9** is treated as a phone number.

### Still open

- Update (2026-12-27): all compose end-to-end suites passed on the server, 19 of 19 (`infra/e2e.sh`).
- Nothing has been verified with real provider keys.
- M5b, together with M4b ([OPEN_QUESTIONS.md](OPEN_QUESTIONS.md) items 5 and 7).
