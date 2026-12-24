-- Guardrail fields. Runs after 002 on each start; every statement is idempotent.

-- pii_counts holds how many distinct values of each type were redacted, never the values.
-- schema_result is '' for a request that asked for no JSON output.
ALTER TABLE traces
    ADD COLUMN IF NOT EXISTS pii_counts Map(LowCardinality(String), UInt32) AFTER saved_micro_inr,
    ADD COLUMN IF NOT EXISTS blocked_topic String DEFAULT '' AFTER pii_counts,
    ADD COLUMN IF NOT EXISTS schema_result LowCardinality(String) DEFAULT '' AFTER blocked_topic;

ALTER TABLE traces_minute
    ADD COLUMN IF NOT EXISTS pii_requests SimpleAggregateFunction(sum, UInt64),
    ADD COLUMN IF NOT EXISTS blocked_requests SimpleAggregateFunction(sum, UInt64),
    ADD COLUMN IF NOT EXISTS schema_repaired SimpleAggregateFunction(sum, UInt64),
    ADD COLUMN IF NOT EXISTS schema_failed SimpleAggregateFunction(sum, UInt64);

-- Replaced in place, as in 002, so no insert into traces is missed.
ALTER TABLE traces_minute_mv MODIFY QUERY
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
    quantilesState(0.5, 0.95)(latency_ms) AS latency_ms,
    countIf(cache = 'exact') AS exact_hits,
    sum(saved_micro_inr) AS saved_micro_inr,
    countIf(notEmpty(pii_counts)) AS pii_requests,
    countIf(blocked_topic != '') AS blocked_requests,
    countIf(schema_result = 'repaired') AS schema_repaired,
    countIf(schema_result = 'failed') AS schema_failed
FROM traces
GROUP BY minute, org_id, team_id, route, served_provider, served_model;
