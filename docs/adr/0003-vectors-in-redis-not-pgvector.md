# ADR-0003: Semantic-cache vectors in Redis 8, not pgvector or Qdrant

**Status:** accepted · 2026-12-21 · the HNSW index was dropped by [ADR-0006](0006-telling-words-gate-the-meaning-match.md); the vectors still live in `redis-cache`

## Context

The brief suggests pgvector or Qdrant for the semantic cache. The cache sits on the hot path and needs sub-millisecond lookup, per-entry expiry (TTL) and automatic removal of old entries when memory is full. The gateway must not touch Postgres while serving a request.

## Decision

Store semantic-cache entries and their HNSW vector index in `redis-cache` (Redis 8 Query Engine), with a `team` tag pre-filter for isolation and a context-hash tag for conversation/prompt-version matching. Blocked-topic exemplar vectors are small and kept in gateway memory.

## Consequences

- TTL and LRU eviction come from Redis itself: no cleanup job.
- Postgres stays off the hot path.
- No extra vector database to run.
- If a future feature needs durable vectors (e.g. document search for agents), pgvector is the natural home for that data; it is a different use case from a cache.
