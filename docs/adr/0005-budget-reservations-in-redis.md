# ADR-0005: Budget reservations in Redis with per-field expiry

**Status:** accepted · 2026-12-24

## Context

A team's ₹ and token budget must hold when many requests run at once on several gateway replicas. The cost of a request is only known after the provider answers, seconds later. Checking "spent < limit" before the call and adding the cost after it lets every concurrent request pass the check, so a burst overspends by its whole size. The gateway must not touch Postgres on the hot path, and the guidelines forbid sweeper loops in Python.

Options considered:

| Option | Problem |
|---|---|
| Check, then add the cost after the call | a burst of N requests overspends by up to N requests |
| Lock per team around the whole call | serialises a team's traffic for the length of a provider call |
| Counter of reserved money, decremented on settle | a replica that dies mid-request never decrements it: the money stays reserved forever, or a sweeper has to find it |
| Reservations in Postgres | Postgres on the hot path |
| **One Redis hash field per in-flight request, with its own expiry** | chosen |

## Decision

- Spend for the month lives in `budget:{team}:{period}` (`spent_micro_inr`, `spent_tokens`). Period = calendar month in IST; the key expires 35 days after the month ends.
- In-flight reservations live in `budget:{team}:{period}:resv`: one field per request (`trace_id` → `"<µ₹> <tokens>"`), each with its own expiry (`HPEXPIRE`, Redis ≥ 7.4), default 5 minutes.
- `preflight.lua` computes `available = limit − spent − Σ reservations` and reserves atomically, in the same script as revocation and the GCRA rate limit, in one round trip. Nothing is written for a refused request.
- Soft budgets (default) reserve `min(estimate, available)`; strict budgets reserve the full estimate or refuse. The estimate uses the most expensive eligible candidate and the output cap.
- `settle_budget.lua` deletes the request's field and adds the provider-reported cost and tokens to `spent`. It runs in the background after the last byte, for every request, budget or not.
- All keys share the `{team}` hash tag, so each script touches one cluster slot.

## Consequences

- Concurrent requests cannot overspend beyond the documented bound: the sum of (actual − reserved) of the requests in flight when the budget ran out.
- A crashed replica's reservation disappears by itself when its field expires; no job looks for it. A request that outlives the field expiry is still charged at settle; it was only unreserved for a while.
- Summing reservations is O(in-flight requests of that team). A team with thousands of concurrent requests would move to per-replica budget leasing (architecture §8); not built until measured.
- Reservations hold money until settled, so concurrent requests against a nearly spent budget can be refused while others are in flight.
- Requires Redis ≥ 7.4 for per-field expiry; the stack runs Redis 8.
- If Redis is unreachable, budgets fail open for 60 s per replica, then fail closed for teams with a budget (architecture §9).
