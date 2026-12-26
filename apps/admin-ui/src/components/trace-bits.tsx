import { Badge, StatusBadge, Table, Td, TextLink } from "@/components/ui";
import { formatInr, formatMs, formatTime } from "@/lib/format";
import type { TraceAttempt, TraceSummary } from "@/lib/types";

export function CacheBadge({ cache }: { cache: string }) {
  if (!cache || cache === "miss" || cache === "bypass") {
    return <span className="text-stone-400">{cache || "—"}</span>;
  }
  return <Badge tone="good">{cache}</Badge>;
}

export function TraceRow({ trace, showTeam = true }: { trace: TraceSummary; showTeam?: boolean }) {
  return (
    <tr>
      <Td className="text-xs text-stone-500">{formatTime(trace.ts)}</Td>
      {showTeam && (
        <Td>
          {trace.team_name || (
            <span className="font-mono text-xs">{trace.team_id.slice(0, 8)}</span>
          )}
        </Td>
      )}
      <Td>{trace.route}</Td>
      <Td>
        <span className="text-xs">
          {trace.served_provider
            ? `${trace.served_provider} · ${trace.served_model}`
            : trace.requested_model || "—"}
        </span>
        {trace.fallback_used && (
          <span className="ml-1">
            <Badge tone="warn">fallback</Badge>
          </span>
        )}
      </Td>
      <Td>
        <StatusBadge code={trace.status_code} />
        {trace.error_code && (
          <span className="ml-1 font-mono text-xs text-stone-500">{trace.error_code}</span>
        )}
      </Td>
      <Td className="tabular-nums">{formatMs(trace.latency_ms)}</Td>
      <Td className="tabular-nums">{trace.prompt_tokens + trace.completion_tokens}</Td>
      <Td className="tabular-nums">{formatInr(trace.cost_micro_inr)}</Td>
      <Td>
        <CacheBadge cache={trace.cache} />
      </Td>
      <Td>
        <TextLink href={`/traces/${encodeURIComponent(trace.trace_id)}`}>Open</TextLink>
      </Td>
    </tr>
  );
}

export const TRACE_HEAD = [
  "Time",
  "Team",
  "Route",
  "Served by",
  "Status",
  "Latency",
  "Tokens",
  "Cost",
  "Cache",
  "",
];

const OUTCOME_TONE: Record<string, "good" | "bad" | "warn" | "neutral"> = {
  succeeded: "good",
  failed: "bad",
  chaos_failed: "bad",
  timeout: "bad",
  skipped: "neutral",
};

export function AttemptList({ attempts }: { attempts: TraceAttempt[] }) {
  if (attempts.length === 0) {
    return (
      <p className="text-sm text-stone-500">
        No provider was called (answered from cache or refused before routing).
      </p>
    );
  }
  return (
    <Table head={["#", "Deployment", "Outcome", "Error", "Status", "Latency"]}>
      {attempts.map((attempt, index) => (
        <tr key={index}>
          <Td className="text-stone-500">{index + 1}</Td>
          <Td className="font-mono text-xs">{attempt.deployment}</Td>
          <Td>
            <Badge tone={OUTCOME_TONE[attempt.outcome] ?? "neutral"}>{attempt.outcome}</Badge>
          </Td>
          <Td className="font-mono text-xs">{attempt.error_class ?? "—"}</Td>
          <Td>{attempt.status_code ?? "—"}</Td>
          <Td className="tabular-nums">{formatMs(attempt.latency_ms)}</Td>
        </tr>
      ))}
    </Table>
  );
}
