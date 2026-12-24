-- Response cache fields. Runs after 001 on each start; every statement is idempotent.

ALTER TABLE traces
    ADD COLUMN IF NOT EXISTS cache LowCardinality(String) DEFAULT 'miss' AFTER error_code,
    ADD COLUMN IF NOT EXISTS saved_micro_inr Int64 DEFAULT 0 AFTER cache;

-- Hit rate per team and minute is exact_hits / requests; saved is what the hits would have cost.
ALTER TABLE traces_minute
    ADD COLUMN IF NOT EXISTS exact_hits SimpleAggregateFunction(sum, UInt64),
    ADD COLUMN IF NOT EXISTS saved_micro_inr SimpleAggregateFunction(sum, Int64);

-- The view writes into traces_minute (TO table), so its query can be replaced in place without
-- dropping it: no insert into traces is missed. Setting the same query again changes nothing.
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
    sum(saved_micro_inr) AS saved_micro_inr
FROM traces
GROUP BY minute, org_id, team_id, route, served_provider, served_model;
