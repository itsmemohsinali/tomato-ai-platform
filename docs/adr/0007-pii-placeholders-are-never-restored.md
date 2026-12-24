# ADR-0007: PII placeholders are never restored

**Status:** accepted · 2026-12-24

## Context

The gateway replaces phone numbers, emails, Aadhaar and PAN numbers with typed placeholders (`[PHONE_1]`, `[EMAIL_1]`, …) before a request reaches any provider. The model then answers in terms of those placeholders. The gateway could keep a per-request map and put the real values back into the answer, so the customer sees "we will call 98765 43210" instead of "we will call [PHONE_1]".

Options considered:

| Option | Problem |
|---|---|
| Restore every placeholder in the answer | a prompt that tricks the model into printing `[PHONE_2]` pulls out a value the caller never typed in this turn (an earlier turn's, or a tool result's); the gateway would then write the real number into the response itself |
| Restore only placeholders the user typed in the same message | the gateway must keep and match a map on every response chunk, including streams split mid-placeholder; cached answers would need the map of the request that is reading them, not the one that wrote them |
| Encrypt values into reversible tokens | a key on the hot path, and the provider sees a token it can carry into its logs |
| **Never restore** | chosen |

## Decision

- Placeholders are one-way. No map from placeholder to value is kept, not even in memory past the redaction call.
- Numbering is by first appearance across the whole request, and the same value gets the same placeholder, so the model can still reason ("the same number twice") and the same conversation gives the same cache key on every turn.
- The exact cache key covers the redacted request only (M5 D7). A cached answer can only ever contain placeholders.

## Consequences

- "Repeat my phone number" returns `[PHONE_1]`. This is the intended behaviour, and a test proves it.
- A reference app that must show a real value to its own customer does so from its own data, not from the model's answer: the refund agent reads the order record it already holds.
- No personal value can leave the gateway in a response, a cached answer, a trace or a log line; the trace keeps counts per type only.
- Answers that quote a redacted value read less naturally. Teams that need the model to see a value (for example to check a format) cannot use redaction for that route; they can use `pii_mode: block` and keep the data out of the prompt altogether.
