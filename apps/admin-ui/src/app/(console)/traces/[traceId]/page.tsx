import { notFound } from "next/navigation";

import { AttemptList, CacheBadge } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Mono,
  PageHeader,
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

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs uppercase tracking-wide text-stone-500">{label}</dt>
      <dd className="mt-0.5 text-sm">{children}</dd>
    </div>
  );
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
      <div className="space-y-6">
        <Card>
          <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Field label="Time">{formatTime(trace.ts)}</Field>
            <Field label="Team">{trace.team_name || <Mono>{trace.team_id}</Mono>}</Field>
            <Field label="Route · strategy">
              {trace.route} · {trace.strategy || "—"}
            </Field>
            <Field label="Status">
              <StatusBadge code={trace.status_code} />{" "}
              {trace.error_code && <Mono>{trace.error_code}</Mono>}
            </Field>
            <Field label="Requested model">{trace.requested_model || "—"}</Field>
            <Field label="Served by">
              {trace.served_provider ? `${trace.served_provider} · ${trace.served_model}` : "—"}{" "}
              {trace.fallback_used && <Badge tone="warn">fallback</Badge>}
            </Field>
            <Field label="Latency · first token">
              {formatMs(trace.latency_ms)} · {formatMs(trace.ttft_ms)}{" "}
              {trace.stream && <Badge>stream</Badge>}
            </Field>
            <Field label="Cost">
              {formatInr(trace.cost_micro_inr)}
              {trace.saved_micro_inr > 0 && (
                <span className="text-stone-500"> (saved {formatInr(trace.saved_micro_inr)})</span>
              )}
            </Field>
            <Field label="Tokens in / out">
              {trace.prompt_tokens} / {trace.completion_tokens}{" "}
              {trace.usage_estimated && <Badge tone="warn">estimated</Badge>}
            </Field>
            <Field label="Cached / cache-write tokens">
              {trace.cached_tokens} / {trace.cache_write_tokens}
            </Field>
            <Field label="Response cache">
              <CacheBadge cache={trace.cache} />
            </Field>
            <Field label="Session">
              {trace.session_id ? (
                <TextLink
                  href={`/sessions/${encodeURIComponent(trace.session_id)}?team=${trace.team_id}`}
                >
                  {trace.session_id}
                </TextLink>
              ) : (
                "—"
              )}
            </Field>
            <Field label="Prompt">
              {trace.prompt_name
                ? `${trace.prompt_name} v${trace.prompt_version}${trace.prompt_label ? ` (@${trace.prompt_label})` : ""}`
                : "—"}
            </Field>
            <Field label="PII redacted">
              {piiCounts.length
                ? piiCounts.map(([kind, count]) => `${kind} × ${count}`).join(", ")
                : "none"}
            </Field>
            <Field label="Blocked topic">{trace.blocked_topic || "—"}</Field>
            <Field label="JSON schema check">{trace.schema_result || "—"}</Field>
            <Field label="API key">
              <Mono>{trace.key_id}</Mono>
            </Field>
          </dl>
        </Card>
        <Card title="Provider attempts">
          <AttemptList attempts={trace.attempts} />
        </Card>
      </div>
    </>
  );
}
