import Link from "next/link";

import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Mono,
  PageHeader,
  Stat,
  Table,
  Td,
  TextLink,
  buttonClass,
  inputClass,
  secondaryButtonClass,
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
        <span className="text-xs text-stone-500">
          production: <Mono>{c.primary_deployments.join(", ")}</Mono>
        </span>
      }
    >
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Stat
          label="Pairs"
          value={formatCount(c.pairs)}
          hint={`${formatCount(c.answered)} answered · ${formatPercent(c.error_rate)} errors`}
        />
        <Stat
          label="Agreement"
          value={formatPercent(c.agreement_rate)}
          hint={`same words, same order · overlap ${formatPercent(c.mean_overlap)}`}
        />
        <Stat
          label="Δ p50 latency"
          value={signedMs(c.delta_p50_latency_ms)}
          hint={`${formatMs(c.primary_p50_latency_ms)} → ${formatMs(c.shadow_p50_latency_ms)}`}
        />
        <Stat
          label="Δ p95 latency"
          value={signedMs(c.delta_p95_latency_ms)}
          hint={`${formatMs(c.primary_p95_latency_ms)} → ${formatMs(c.shadow_p95_latency_ms)}`}
        />
        <Stat
          label="Δ cost"
          value={signedInr(c.delta_cost_micro_inr)}
          hint={`${formatInr(c.primary_cost_micro_inr)} → ${formatInr(c.shadow_cost_micro_inr)}`}
        />
      </div>
      <h3 className="mb-2 mt-5 text-sm font-semibold">Latest sample pairs</h3>
      <Table
        head={["Time", "Production answer", "Candidate answer", "Latency", "Cost", "Match"]}
        empty={c.samples.length === 0}
      >
        {c.samples.map((sample) => (
          <tr key={sample.trace_id}>
            <Td>
              <TextLink href={`/traces/${encodeURIComponent(sample.trace_id)}`}>
                {formatTime(sample.ts)}
              </TextLink>
            </Td>
            <Td className="max-w-sm whitespace-pre-wrap">{sample.primary_output}</Td>
            <Td className="max-w-sm whitespace-pre-wrap">
              {sample.shadow_error ? (
                <Badge tone="bad">{sample.shadow_error}</Badge>
              ) : (
                sample.shadow_output
              )}
            </Td>
            <Td className="tabular-nums">
              {formatMs(sample.primary_latency_ms)} → {formatMs(sample.shadow_latency_ms)}
            </Td>
            <Td className="tabular-nums">
              {formatInr(sample.primary_cost_micro_inr)} → {formatInr(sample.shadow_cost_micro_inr)}
            </Td>
            <Td>
              {sample.shadow_error ? (
                "—"
              ) : sample.exact_match ? (
                <Badge tone="good">same</Badge>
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
      <div className="space-y-6">
        <Card>
          <form method="get" className="grid gap-3 md:grid-cols-4">
            <label className="text-sm">
              <span className="mb-1 block text-stone-500">Team</span>
              <select name="team" defaultValue={teamId ?? ""} className={inputClass}>
                <option value="">All teams</option>
                {teams.map((team) => (
                  <option key={team.id} value={team.id}>
                    {team.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="text-sm">
              <span className="mb-1 block text-stone-500">Route</span>
              <input
                name="route"
                defaultValue={route}
                maxLength={64}
                placeholder="any"
                className={inputClass}
              />
            </label>
            <label className="text-sm">
              <span className="mb-1 block text-stone-500">Window (hours)</span>
              <input
                name="hours"
                type="number"
                min={1}
                max={720}
                defaultValue={hours}
                className={inputClass}
              />
            </label>
            <div className="flex items-end gap-2">
              <button type="submit" className={buttonClass}>
                Filter
              </button>
              <Link href="/shadow" className={secondaryButtonClass}>
                Reset
              </Link>
            </div>
          </form>
        </Card>
        {report === null ? (
          <AnalyticsUnavailable />
        ) : report.comparisons.length === 0 ? (
          <Card>
            <p className="text-sm text-stone-500">
              No shadow results in this window. Give a route a candidate (
              <Mono>{'"shadow": {"deployment": "…", "sample_rate": 0.1}'}</Mono> on the team page)
              and run the shadow worker.
            </p>
          </Card>
        ) : (
          report.comparisons.map((comparison) => (
            <Comparison
              key={`${comparison.team_id}-${comparison.route}-${comparison.candidate}`}
              comparison={comparison}
            />
          ))
        )}
      </div>
    </>
  );
}
