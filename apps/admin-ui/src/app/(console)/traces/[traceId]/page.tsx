import { notFound } from "next/navigation";

import { AttemptList, CacheBadge } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Detail,
  DetailList,
  Mono,
  PageHeader,
  Stack,
  StatusBadge,
  TextLink,
} from "@/components/ui";
import { ApiError, analytics, controlPlane } from "@/lib/api";
import { formatInr, formatMs, formatTime } from "@/lib/format";
import type { TraceDetail } from "@/lib/types";

async function load(traceId: string): Promise<TraceDetail | null> {
  try {
    return await analytics(() =>
      controlPlane<TraceDetail>(`/traces/${encodeURIComponent(traceId)}`),
    );
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      notFound();
    }
    throw error;
  }
}

export default async function TracePage({ params }: PageProps<"/traces/[traceId]">) {
  const { traceId } = await params;
  const trace = await load(traceId);
  if (trace === null) {
    return (
      <>
        <PageHeader title="Trace" />
        <AnalyticsUnavailable />
      </>
    );
  }
  const piiCounts = Object.entries(trace.pii_counts);

  return (
    <>
      <PageHeader title="Trace" description={<Mono>{trace.trace_id}</Mono>} />
      <Stack>
        <Card>
          <DetailList>
            <Detail label="Time">{formatTime(trace.ts)}</Detail>
            <Detail label="Team">{trace.team_name || <Mono>{trace.team_id}</Mono>}</Detail>
            <Detail label="Route · strategy">
              {trace.route} · {trace.strategy || "—"}
            </Detail>
            <Detail label="Status">
              <StatusBadge code={trace.status_code} />{" "}
              {trace.error_code && <Mono>{trace.error_code}</Mono>}
            </Detail>
            <Detail label="Requested model">{trace.requested_model || "—"}</Detail>
            <Detail label="Served by">
              {trace.served_provider ? `${trace.served_provider} · ${trace.served_model}` : "—"}{" "}
              {trace.fallback_used && <Badge tone="warning">fallback</Badge>}
            </Detail>
            <Detail label="Latency · first token">
              {formatMs(trace.latency_ms)} · {formatMs(trace.ttft_ms)}{" "}
              {trace.stream && <Badge>stream</Badge>}
            </Detail>
            <Detail label="Cost">
              {formatInr(trace.cost_micro_inr)}
              {trace.saved_micro_inr > 0 && (
                <span className="text-ink-muted"> (saved {formatInr(trace.saved_micro_inr)})</span>
              )}
            </Detail>
            <Detail label="Tokens in / out">
              {trace.prompt_tokens} / {trace.completion_tokens}{" "}
              {trace.usage_estimated && <Badge tone="warning">estimated</Badge>}
            </Detail>
            <Detail label="Cached / cache-write tokens">
              {trace.cached_tokens} / {trace.cache_write_tokens}
            </Detail>
            <Detail label="Response cache">
              <CacheBadge cache={trace.cache} />
              {trace.cache_similarity !== null && (
                <span className="text-ink-muted">
                  {" "}
                  {Math.round(trace.cache_similarity * 100)}% alike
                </span>
              )}
            </Detail>
            <Detail label="Session">
              {trace.session_id ? (
                <TextLink
                  href={`/sessions/${encodeURIComponent(trace.session_id)}?team=${trace.team_id}`}
                >
                  {trace.session_id}
                </TextLink>
              ) : (
                "—"
              )}
            </Detail>
            <Detail label="Prompt">
              {trace.prompt_name
                ? `${trace.prompt_name} v${trace.prompt_version}${trace.prompt_label ? ` (@${trace.prompt_label})` : ""}`
                : "—"}
            </Detail>
            <Detail label="PII redacted">
              {piiCounts.length
                ? piiCounts.map(([kind, count]) => `${kind} × ${count}`).join(", ")
                : "none"}
            </Detail>
            <Detail label="Blocked topic">{trace.blocked_topic || "—"}</Detail>
            <Detail label="JSON schema check">{trace.schema_result || "—"}</Detail>
            <Detail label="API key">
              <Mono>{trace.key_id}</Mono>
            </Detail>
          </DetailList>
        </Card>
        <Card title="Provider attempts">
          <AttemptList attempts={trace.attempts} />
        </Card>
      </Stack>
    </>
  );
}
