import Link from "next/link";

import { BarSeriesChart, LineSeriesChart } from "@/components/lazy-charts";
import { TeamPicker } from "@/components/team-picker";
import { AnalyticsUnavailable, Card, PageHeader, Stat, Table, Td, TextLink } from "@/components/ui";
import { analytics, controlPlane } from "@/lib/api";
import { formatCount, formatInr, formatMs, formatPercent } from "@/lib/format";
import { boundedInt, query, uuidOrUndefined } from "@/lib/params";
import type { Dashboard, Team } from "@/lib/types";

const WINDOWS = [1, 6, 24, 168, 720];
const MICRO = 1_000_000;

function windowLabel(hours: number): string {
  return hours < 24 ? `${hours} h` : `${hours / 24} d`;
}

export default async function DashboardPage({ searchParams }: PageProps<"/">) {
  const params = await searchParams;
  const hours = boundedInt(params.hours, 24, 1, 720);
  const teamId = uuidOrUndefined(params.team);
  const [dashboard, { teams }] = await Promise.all([
    analytics(() => controlPlane<Dashboard>(`/dashboard${query({ hours, team_id: teamId })}`)),
    controlPlane<{ teams: Team[] }>("/teams"),
  ]);

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Requests, latency, errors and spend from the per-minute trace rollup."
        actions={
          <div className="flex flex-wrap items-center gap-3">
            <TeamPicker teams={teams} selected={teamId} allowAll />
            <div
              role="group"
              aria-label="Time window"
              className="flex rounded-md border border-stone-300 bg-white text-sm"
            >
              {WINDOWS.map((value) => (
                <Link
                  key={value}
                  href={`/${query({ hours: value, team: teamId })}`}
                  aria-current={value === hours ? "true" : undefined}
                  className={`px-3 py-2 first:rounded-l-md last:rounded-r-md ${
                    value === hours
                      ? "bg-tomato-600 text-white"
                      : "text-stone-600 hover:bg-stone-50"
                  }`}
                >
                  {windowLabel(value)}
                </Link>
              ))}
            </div>
          </div>
        }
      />
      {dashboard === null ? (
        <AnalyticsUnavailable />
      ) : (
        <DashboardBody dashboard={dashboard} hours={hours} />
      )}
    </>
  );
}

function DashboardBody({ dashboard, hours }: { dashboard: Dashboard; hours: number }) {
  const { total } = dashboard;
  const hourly = dashboard.hourly.map((hour) => ({
    hour: new Date(hour.hour).toLocaleString("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      hour: "2-digit",
      hour12: false,
    }),
    p50: Math.round(hour.p50_latency_ms),
    p95: Math.round(hour.p95_latency_ms),
    requests: hour.requests,
    errors: hour.client_errors + hour.server_errors,
  }));
  const spend = dashboard.teams.slice(0, 12).map((team) => ({
    team: team.team_name || team.team_id.slice(0, 8),
    spend: team.spend_micro_inr / MICRO,
    saved: team.saved_micro_inr / MICRO,
  }));

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Stat
          label="Requests"
          value={formatCount(total.requests)}
          hint={`last ${windowLabel(hours)}`}
        />
        <Stat
          label="Error rate"
          value={formatPercent(total.error_rate)}
          hint={`${total.client_errors} 4xx · ${total.server_errors} 5xx`}
        />
        <Stat label="p50 latency" value={formatMs(total.p50_latency_ms)} />
        <Stat label="p95 latency" value={formatMs(total.p95_latency_ms)} />
        <Stat
          label="Spend"
          value={formatInr(total.spend_micro_inr)}
          hint={`${formatInr(total.saved_micro_inr)} saved by cache`}
        />
        <Stat
          label="Cache hits"
          value={formatPercent(total.cache_hit_rate)}
          hint={`fallback ${formatPercent(total.fallback_rate)}`}
        />
      </div>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Latency per hour">
          <LineSeriesChart
            rows={hourly}
            x="hour"
            unit=" ms"
            series={[
              { key: "p50", label: "p50", color: "#0f766e" },
              { key: "p95", label: "p95", color: "#d93f1c" },
            ]}
          />
        </Card>
        <Card title="Spend by team (₹)">
          <BarSeriesChart
            rows={spend}
            x="team"
            series={[
              { key: "spend", label: "Spend", color: "#d93f1c" },
              { key: "saved", label: "Saved by cache", color: "#0f766e" },
            ]}
          />
        </Card>
      </div>
      <Card title="Requests and errors per hour">
        <LineSeriesChart
          rows={hourly}
          x="hour"
          series={[
            { key: "requests", label: "Requests", color: "#57534e" },
            { key: "errors", label: "Errors", color: "#dc2626" },
          ]}
        />
      </Card>
      <Card title="By team">
        <Table
          head={[
            "Team",
            "Requests",
            "Error rate",
            "p50",
            "p95",
            "Spend",
            "Saved",
            "Tokens in / out",
            "Cache hits",
            "Fallback",
            "",
          ]}
          empty={dashboard.teams.length === 0}
        >
          {dashboard.teams.map((team) => (
            <tr key={team.team_id}>
              <Td className="font-medium">
                {team.team_name || <span className="font-mono text-xs">{team.team_id}</span>}
              </Td>
              <Td className="tabular-nums">{formatCount(team.requests)}</Td>
              <Td className="tabular-nums">{formatPercent(team.error_rate)}</Td>
              <Td className="tabular-nums">{formatMs(team.p50_latency_ms)}</Td>
              <Td className="tabular-nums">{formatMs(team.p95_latency_ms)}</Td>
              <Td className="tabular-nums">{formatInr(team.spend_micro_inr)}</Td>
              <Td className="tabular-nums">{formatInr(team.saved_micro_inr)}</Td>
              <Td className="tabular-nums">
                {formatCount(team.prompt_tokens)} / {formatCount(team.completion_tokens)}
              </Td>
              <Td className="tabular-nums">{formatPercent(team.cache_hit_rate)}</Td>
              <Td className="tabular-nums">{formatPercent(team.fallback_rate)}</Td>
              <Td>
                <TextLink href={`/traces${query({ team: team.team_id, hours })}`}>Traces</TextLink>
              </Td>
            </tr>
          ))}
        </Table>
      </Card>
    </div>
  );
}
