-- Meaning-match cache fields. Runs after 005 on each start; every statement is idempotent.

-- How alike the two questions were, 0 to 1; NULL unless cache = 'semantic'.
ALTER TABLE traces
    ADD COLUMN IF NOT EXISTS cache_similarity Nullable(Float32) AFTER saved_micro_inr;

-- Hit rate per team and minute is (exact_hits + semantic_hits) / requests.
ALTER TABLE traces_minute
    ADD COLUMN IF NOT EXISTS semantic_hits SimpleAggregateFunction(sum, UInt64);

-- Replaced in place, as in 002 and 003, so no insert into traces is missed.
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
    countIf(schema_result = 'failed') AS schema_failed,
    countIf(cache = 'semantic') AS semantic_hits
FROM traces
GROUP BY minute, org_id, team_id, route, served_provider, served_model;
