-- Trace store: one row per gateway request, written by the trace worker in batches.
-- Delivery is at least once. ReplacingMergeTree keeps one row per sorting key (the last
-- ingested) as parts merge, so a redelivered event is harmless. Reads that must not see a
-- not-yet-merged duplicate use FINAL. Every statement is idempotent: the file runs on each start.

CREATE TABLE IF NOT EXISTS traces
(
    trace_id String,
    ts DateTime64(3, 'UTC'),
    org_id LowCardinality(String),
    team_id LowCardinality(String),
    key_id LowCardinality(String),
    route LowCardinality(String),
    requested_model LowCardinality(String),
    stream Bool,
    strategy LowCardinality(String),
    served_provider LowCardinality(String),
    served_model LowCardinality(String),
    attempts Array(Tuple(
        deployment String,
        provider LowCardinality(String),
        outcome LowCardinality(String),
        error_class LowCardinality(Nullable(String)),
        status_code Nullable(UInt16),
        latency_ms Nullable(UInt32)
    )),
    fallback_used Bool,
    prompt_tokens UInt32,
    completion_tokens UInt32,
    cached_tokens UInt32,
    cache_write_tokens UInt32,
    cost_micro_inr Int64,
    usage_estimated Bool,
    latency_ms UInt32,
    ttft_ms Nullable(UInt32),
    status_code UInt16,
    error_code LowCardinality(String),
    ingested_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(ts)
ORDER BY (org_id, team_id, ts, trace_id)
TTL toDateTime(ts) + INTERVAL 400 DAY
-- The server remembers a checksum of the last 1000 inserts: a retried batch (the same rows
-- again) is dropped instead of stored twice.
SETTINGS non_replicated_deduplication_window = 1000;

-- Per-minute rollup for dashboards. Sums are read with sum() and latency with
-- quantilesMerge(0.5, 0.95)(latency_ms), so a month of data is thousands of rows, not millions.
CREATE TABLE IF NOT EXISTS traces_minute
(
    minute DateTime('UTC'),
    org_id LowCardinality(String),
    team_id LowCardinality(String),
    route LowCardinality(String),
    served_provider LowCardinality(String),
    served_model LowCardinality(String),
    requests SimpleAggregateFunction(sum, UInt64),
    client_errors SimpleAggregateFunction(sum, UInt64),
    server_errors SimpleAggregateFunction(sum, UInt64),
    fallbacks SimpleAggregateFunction(sum, UInt64),
    prompt_tokens SimpleAggregateFunction(sum, UInt64),
    completion_tokens SimpleAggregateFunction(sum, UInt64),
    cost_micro_inr SimpleAggregateFunction(sum, Int64),
    latency_ms AggregateFunction(quantiles(0.5, 0.95), UInt32)
)
ENGINE = AggregatingMergeTree
PARTITION BY toYYYYMM(minute)
ORDER BY (org_id, team_id, minute, route, served_provider, served_model)
TTL minute + INTERVAL 400 DAY
-- Lets a retried batch that `traces` drops be dropped here too, so it is not counted twice.
SETTINGS non_replicated_deduplication_window = 1000;

-- Fed by each insert into `traces`. A retried batch is dropped before it gets here. An event
-- inserted twice in different batches (a worker died between insert and acknowledge, and the
-- redelivered batch was grouped differently) is counted twice here. Exact totals come from
-- `traces FINAL`.
CREATE MATERIALIZED VIEW IF NOT EXISTS traces_minute_mv TO traces_minute AS
SELECT
    toStartOfMinute(ts) AS minute,
    org_id,
    team_id,
    route,
    served_provider,
    served_model,
    count() AS requests,
    countIf(status_code >= 400 AND status_code < 500) AS client_errors,
    countIf(status_code >= 500) AS server_errors,
    countIf(fallback_used) AS fallbacks,
    sum(prompt_tokens) AS prompt_tokens,
    sum(completion_tokens) AS completion_tokens,
    sum(cost_micro_inr) AS cost_micro_inr,
    quantilesState(0.5, 0.95)(latency_ms) AS latency_ms
FROM traces
GROUP BY minute, org_id, team_id, route, served_provider, served_model;
