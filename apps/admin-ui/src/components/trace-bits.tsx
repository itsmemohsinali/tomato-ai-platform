import { Badge, Muted, RowLink, StatusBadge, Table, Td, type Column } from "@/components/ui";
import { formatInr, formatMs, formatTime } from "@/lib/format";
import type { TraceAttempt, TraceSummary } from "@/lib/types";

const CACHE_HIT_LABEL: Record<string, string> = { exact: "same words", semantic: "same meaning" };

export function CacheBadge({ cache }: { cache: string }) {
  if (!cache || cache === "miss" || cache === "bypass") {
    return <span className="text-ink-muted">{cache || "—"}</span>;
  }
  return <Badge tone="success">{CACHE_HIT_LABEL[cache] ?? cache}</Badge>;
}

const TRACE_HEAD: Column[] = [
  "Time",
  "Team",
  "Route",
  "Served by",
  "Status",
  { label: "Latency", numeric: true },
  { label: "Tokens", numeric: true },
  { label: "Cost", numeric: true },
  "Cache",
  "",
];

export function TraceTable({ traces }: { traces: TraceSummary[] }) {
  return (
    <Table head={TRACE_HEAD} empty={traces.length === 0 && "No requests match these filters."}>
      {traces.map((trace) => (
        <tr key={trace.trace_id}>
          <Td look="muted">{formatTime(trace.ts)}</Td>
          <Td look={trace.team_name ? "plain" : "mono"}>
            {trace.team_name || trace.team_id.slice(0, 8)}
          </Td>
          <Td>{trace.route}</Td>
          <Td>
            <span className="inline-flex items-center gap-2">
              {trace.served_provider
                ? `${trace.served_provider} · ${trace.served_model}`
                : trace.requested_model || "—"}
              {trace.fallback_used && <Badge tone="warning">fallback</Badge>}
            </span>
          </Td>
          <Td>
            <span className="inline-flex items-center gap-2">
              <StatusBadge code={trace.status_code} />
              {trace.error_code && (
                <span className="font-mono text-xs text-ink-muted">{trace.error_code}</span>
              )}
            </span>
          </Td>
          <Td numeric>{formatMs(trace.latency_ms)}</Td>
          <Td numeric>{trace.prompt_tokens + trace.completion_tokens}</Td>
          <Td numeric>{formatInr(trace.cost_micro_inr)}</Td>
          <Td>
            <CacheBadge cache={trace.cache} />
          </Td>
          <Td>
            <RowLink href={`/traces/${encodeURIComponent(trace.trace_id)}`}>Open</RowLink>
          </Td>
        </tr>
      ))}
    </Table>
  );
}

const OUTCOME_TONE: Record<string, "success" | "danger" | "neutral"> = {
  succeeded: "success",
  failed: "danger",
  chaos_failed: "danger",
  timeout: "danger",
  skipped: "neutral",
};

export function AttemptList({ attempts }: { attempts: TraceAttempt[] }) {
  if (attempts.length === 0) {
    return <Muted>No provider was called (answered from cache or refused before routing).</Muted>;
  }
  return (
    <Table
      head={["#", "Deployment", "Outcome", "Error", "Status", { label: "Latency", numeric: true }]}
    >
      {attempts.map((attempt, index) => (
        <tr key={index}>
          <Td look="muted">{index + 1}</Td>
          <Td look="mono">{attempt.deployment}</Td>
          <Td>
            <Badge tone={OUTCOME_TONE[attempt.outcome] ?? "neutral"}>{attempt.outcome}</Badge>
          </Td>
          <Td look="mono">{attempt.error_class ?? "—"}</Td>
          <Td>{attempt.status_code ?? "—"}</Td>
          <Td numeric>{formatMs(attempt.latency_ms)}</Td>
        </tr>
      ))}
    </Table>
  );
}
