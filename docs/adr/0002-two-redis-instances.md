# ADR-0002: Two Redis instances split by eviction policy

**Status:** accepted · 2026-12-21

## Context

Redis holds two very different kinds of data:

- **State** that must never disappear silently: rate-limit counters, budget spend and reservations, circuit breakers, key revocations, config projection, queues.
- **Cache** that may disappear at any time: exact and semantic response cache.

One `maxmemory-policy` cannot serve both. `noeviction` makes a full cache reject writes; `allkeys-lru` could evict a budget counter, which is a money bug.

## Decision

Run two Redis 8 instances:

| Instance | Policy | Persistence |
|---|---|---|
| `redis-state` | `noeviction` | AOF `everysec` |
| `redis-cache` | `allkeys-lru` | none |

`redis-cache` is added to the stack in the phase that first uses it (semantic cache).

## Consequences

- Losing or flushing the cache never affects limits or money.
- Two connection pools in the gateway; each Redis call states its failure behaviour (state: documented fail-open/closed; cache: miss).
