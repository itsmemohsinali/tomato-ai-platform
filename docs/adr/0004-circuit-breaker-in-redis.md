# ADR-0004: Circuit breaker in Redis Lua, shared by all gateway replicas

**Status:** accepted · 2026-12-23

## Context

The gateway runs as several replicas. A provider outage must stop traffic to that provider quickly and from every replica, and recovery must be tested carefully, not by every waiting request at once. The coding guidelines forbid in-process breakers and timer loops in Python.

Options considered:

| Option | Problem |
|---|---|
| Breaker object per process | each replica needs its own failures to trip (N× slower), replicas disagree, state lost on restart |
| Python breaker with state in Redis, read-modify-write | races between replicas: two can both close or both open |
| Background job that moves open → half-open | a polling loop, and one more thing that can stop |
| **Redis keys + Lua script** | chosen |

## Decision

- Per provider, keys share the `{provider}` hash tag: `cb:{p}` (state hash), `cb:{p}:win` (per-second outcome buckets), `cb:{p}:open` (marker with TTL = cooldown), `cb:{p}:probe` (half-open probe slot).
- `record_breaker_outcome.lua` records an outcome and applies every transition atomically: open at ≥ 50 % failures over 30 s with ≥ 10 calls, or 5 consecutive failures; in half-open, 3 probe successes close it and a probe failure reopens with the cooldown doubled (cap 5 min). Time comes from Redis `TIME`.
- Open → half-open is the TTL of `cb:{p}:open` expiring; no job runs.
- One probe at a time: `SET cb:{p}:probe <trace_id> NX PX 10000`.
- A 429 is not a breaker failure; it sets `cooldown:{p}` for the `Retry-After` period. Chaos never writes breaker state.
- Reads are one pipelined round trip per request; writes are background tasks the response does not wait for. Redis errors make reads fail open.

## Consequences

- Every replica sees the same state within one Redis round trip; a trip on one replica protects the others immediately.
- Breaker logic is one Lua file, tested against a real Redis.
- Breaker bookkeeping can lose an outcome if a replica dies mid-write; that delays a trip by at most one call.
- Redis time cannot be faked in tests: breaker tests shorten cooldowns and wait them out.
