-- Prompt and session fields. Runs after 003 on each start; every statement is idempotent.

-- prompt_version 0 and empty strings mean the request named no prompt or session.
-- prompt_label is the label asked for; it is empty when the caller pinned a version.
ALTER TABLE traces
    ADD COLUMN IF NOT EXISTS prompt_name LowCardinality(String) DEFAULT '' AFTER schema_result,
    ADD COLUMN IF NOT EXISTS prompt_version UInt32 DEFAULT 0 AFTER prompt_name,
    ADD COLUMN IF NOT EXISTS prompt_label LowCardinality(String) DEFAULT '' AFTER prompt_version,
    ADD COLUMN IF NOT EXISTS session_id String DEFAULT '' AFTER prompt_label;

-- Looking up one request or one conversation filters on a value the sort key does not lead
-- with; these skip indexes let such a query read only the granules that can hold it.
ALTER TABLE traces
    ADD INDEX IF NOT EXISTS idx_trace_id trace_id TYPE bloom_filter(0.01) GRANULARITY 4,
    ADD INDEX IF NOT EXISTS idx_session_id session_id TYPE bloom_filter(0.01) GRANULARITY 4;
