-- Shadow comparisons: one row per sampled request, written by the shadow worker in batches.
-- The worker may replay a message twice (it died before acknowledging), so the sorting key ends
-- in the stream message id and ReplacingMergeTree keeps one row per message; reads use FINAL.
-- Outputs are stored with personal data redacted and cut to a few thousand characters: they
-- are for reading sample pairs, not an archive. Kept 30 days.

CREATE TABLE IF NOT EXISTS shadow_results
(
    message_id String,
    trace_id String,
    ts DateTime64(3, 'UTC'),
    org_id LowCardinality(String),
    team_id LowCardinality(String),
    route LowCardinality(String),
    candidate LowCardinality(String),
    primary_deployment LowCardinality(String),
    primary_output String,
    primary_latency_ms UInt32,
    primary_cost_micro_inr Int64,
    primary_completion_tokens UInt32,
    shadow_trace_id String,
    shadow_status UInt16,
    -- Empty when the candidate answered; otherwise the gateway's error code, `timeout`, or
    -- `served_by_other_model`.
    shadow_error LowCardinality(String),
    shadow_output String,
    shadow_latency_ms UInt32,
    shadow_cost_micro_inr Int64,
    shadow_completion_tokens UInt32,
    -- Same words in the same order, ignoring case and punctuation.
    exact_match Bool,
    -- Shared distinct words over all distinct words of the two answers (Jaccard), 0 to 1.
    overlap Float32,
    shadowed_at DateTime64(3, 'UTC') DEFAULT now64(3)
)
ENGINE = ReplacingMergeTree(shadowed_at)
PARTITION BY toYYYYMM(ts)
ORDER BY (org_id, team_id, route, candidate, ts, message_id)
TTL toDateTime(ts) + INTERVAL 30 DAY;
