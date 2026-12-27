import { ReportFilter } from "@/components/report-filter";
import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Metric,
  Mono,
  Muted,
  PageHeader,
  Stack,
  Table,
  Td,
  TextLink,
} from "@/components/ui";
import { analytics, controlPlane } from "@/lib/api";
import { formatCount, formatInr, formatMs, formatPercent, formatTime } from "@/lib/format";
import { boundedInt, one, query, uuidOrUndefined } from "@/lib/params";
import type { ShadowComparison, ShadowReport, Team } from "@/lib/types";

function signedMs(value: number): string {
  return `${value > 0 ? "+" : ""}${formatMs(value)}`;
}

function signedInr(value: number): string {
  return `${value > 0 ? "+" : ""}${formatInr(value)}`;
}

function Comparison({ comparison }: { comparison: ShadowComparison }) {
  const c = comparison;
  return (
    <Card
      title={`${c.team_name || c.team_id} · ${c.route} → ${c.candidate}`}
      actions={
        <span className="text-xs text-ink-muted">
          production: <Mono>{c.primary_deployments.join(", ")}</Mono>
        </span>
      }
    >
      <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
        <Metric
          label="Pairs"
          value={formatCount(c.pairs)}
          hint={`${formatCount(c.answered)} answered · ${formatPercent(c.error_rate)} errors`}
        />
        <Metric
          label="Agreement"
          value={formatPercent(c.agreement_rate)}
          hint={`same words, same order · overlap ${formatPercent(c.mean_overlap)}`}
        />
        <Metric
          label="Δ p50 latency"
          value={signedMs(c.delta_p50_latency_ms)}
          hint={`${formatMs(c.primary_p50_latency_ms)} → ${formatMs(c.shadow_p50_latency_ms)}`}
        />
        <Metric
          label="Δ p95 latency"
          value={signedMs(c.delta_p95_latency_ms)}
          hint={`${formatMs(c.primary_p95_latency_ms)} → ${formatMs(c.shadow_p95_latency_ms)}`}
        />
        <Metric
          label="Δ cost"
          value={signedInr(c.delta_cost_micro_inr)}
          hint={`${formatInr(c.primary_cost_micro_inr)} → ${formatInr(c.shadow_cost_micro_inr)}`}
        />
      </div>
      <h3 className="mt-4 mb-2 font-medium">Latest sample pairs</h3>
      <Table
        head={[
          "Time",
          "Production answer",
          "Candidate answer",
          { label: "Latency", numeric: true },
          { label: "Cost", numeric: true },
          "Match",
        ]}
        empty={c.samples.length === 0 && "No sample pairs yet."}
      >
        {c.samples.map((sample) => (
          <tr key={sample.trace_id}>
            <Td>
              <TextLink href={`/traces/${encodeURIComponent(sample.trace_id)}`}>
                {formatTime(sample.ts)}
              </TextLink>
            </Td>
            <Td wrap className="max-w-sm">
              {sample.primary_output}
            </Td>
            <Td wrap className="max-w-sm">
              {sample.shadow_error ? (
                <Badge tone="danger">{sample.shadow_error}</Badge>
              ) : (
                sample.shadow_output
              )}
            </Td>
            <Td numeric>
              {formatMs(sample.primary_latency_ms)} → {formatMs(sample.shadow_latency_ms)}
            </Td>
            <Td numeric>
              {formatInr(sample.primary_cost_micro_inr)} → {formatInr(sample.shadow_cost_micro_inr)}
            </Td>
            <Td>
              {sample.shadow_error ? (
                "—"
              ) : sample.exact_match ? (
                <Badge tone="success">same</Badge>
              ) : (
                <Badge tone="neutral">{formatPercent(sample.overlap, 0)} overlap</Badge>
              )}
            </Td>
          </tr>
        ))}
      </Table>
    </Card>
  );
}

export default async function ShadowPage({ searchParams }: PageProps<"/shadow">) {
  const params = await searchParams;
  const hours = boundedInt(params.hours, 24, 1, 720);
  const teamId = uuidOrUndefined(params.team);
  const route = (one(params.route) ?? "").slice(0, 64);
  const [report, { teams }] = await Promise.all([
    analytics(() =>
      controlPlane<ShadowReport>(`/shadow${query({ hours, team_id: teamId, route })}`),
    ),
    controlPlane<{ teams: Team[] }>("/teams"),
  ]);

  return (
    <>
      <PageHeader
        title="Shadow traffic"
        description="A sampled copy of each route's real requests, replayed on a candidate model after the user is answered. Δ is candidate minus production, over the pairs the candidate answered."
      />
      <Stack>
        <ReportFilter
          teams={teams}
          teamId={teamId}
          route={route}
          hours={hours}
          resetHref="/shadow"
        />
        {report === null ? (
          <AnalyticsUnavailable />
        ) : report.comparisons.length === 0 ? (
          <Card>
            <Muted>
              No shadow results in this window. Give a route a candidate (
              <Mono>{'"shadow": {"deployment": "…", "sample_rate": 0.1}'}</Mono> on the team page)
              and run the shadow worker.
            </Muted>
          </Card>
        ) : (
          report.comparisons.map((comparison) => (
            <Comparison
              key={`${comparison.team_id}-${comparison.route}-${comparison.candidate}`}
              comparison={comparison}
            />
          ))
        )}
      </Stack>
    </>
  );
}
