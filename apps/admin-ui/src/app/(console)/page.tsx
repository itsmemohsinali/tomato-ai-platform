import { Activity, Gauge, IndianRupee, Timer, TriangleAlert, Zap } from "lucide-react";

import { BarSeriesChart, LineSeriesChart } from "@/components/lazy-charts";
import { TeamPicker } from "@/components/team-picker";
import {
  AnalyticsUnavailable,
  Card,
  Columns,
  PageHeader,
  Segmented,
  Stack,
  StatCard,
  Table,
  Td,
  TextLink,
} from "@/components/ui";
import { analytics, controlPlane, teamChoices } from "@/lib/api";
import { formatCount, formatInr, formatMs, formatPercent } from "@/lib/format";
import { boundedInt, query, uuidOrUndefined } from "@/lib/params";
import type { Dashboard, Figures } from "@/lib/types";

const WINDOWS = [1, 6, 24, 168, 720];
const MICRO = 1_000_000;

function windowLabel(hours: number): string {
  return hours < 24 ? `${hours} h` : `${hours / 24} d`;
}

export default async function DashboardPage({ searchParams }: PageProps<"/">) {
  const params = await searchParams;
  const hours = boundedInt(params.hours, 24, 1, 720);
  const teamId = uuidOrUndefined(params.team);
  const [dashboard, { teams, selected }] = await Promise.all([
    analytics(() => controlPlane<Dashboard>(`/dashboard${query({ hours, team_id: teamId })}`)),
    teamChoices(teamId),
  ]);

  return (
    <>
      <PageHeader
        title="Dashboard"
        description="Requests, latency, errors and spend from the per-minute trace rollup."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <TeamPicker teams={teams} selected={selected} allowAll />
            <Segmented
              label="Time window"
              options={WINDOWS.map((value) => ({
                label: windowLabel(value),
                href: `/${query({ hours: value, team: teamId })}`,
                current: value === hours,
              }))}
            />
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

  const trend = (pick: (hour: Figures) => number) => dashboard.hourly.map(pick);

  return (
    <Stack>
      <Columns count={3}>
        <StatCard
          label="Requests"
          icon={Activity}
          tone="purple"
          value={formatCount(total.requests)}
          hint={`last ${windowLabel(hours)}`}
          trend={trend((hour) => hour.requests)}
        />
        <StatCard
          label="Error rate"
          icon={TriangleAlert}
          tone="red"
          value={formatPercent(total.error_rate)}
          hint={`${total.client_errors} 4xx · ${total.server_errors} 5xx`}
          trend={trend((hour) => hour.error_rate)}
          trendMax={1}
        />
        <StatCard
          label="Spend"
          icon={IndianRupee}
          tone="orange"
          value={formatInr(total.spend_micro_inr)}
          hint={`${formatInr(total.saved_micro_inr)} saved by cache`}
          trend={trend((hour) => hour.spend_micro_inr)}
        />
        <StatCard
          label="p50 latency"
          icon={Timer}
          tone="blue"
          value={formatMs(total.p50_latency_ms)}
          hint="half of requests are faster"
          trend={trend((hour) => hour.p50_latency_ms)}
        />
        <StatCard
          label="p95 latency"
          icon={Gauge}
          tone="orange"
          value={formatMs(total.p95_latency_ms)}
          hint="95% of requests are faster"
          trend={trend((hour) => hour.p95_latency_ms)}
        />
        <StatCard
          label="Cache hits"
          icon={Zap}
          tone="green"
          value={formatPercent(total.cache_hit_rate)}
          hint={`fallback ${formatPercent(total.fallback_rate)}`}
          trend={trend((hour) => hour.cache_hit_rate)}
          trendMax={1}
        />
      </Columns>
      <Columns count={2}>
        <Card title="Latency per hour">
          <LineSeriesChart
            rows={hourly}
            x="hour"
            unit=" ms"
            series={[
              { key: "p50", label: "p50", color: "blue" },
              { key: "p95", label: "p95", color: "orange" },
            ]}
          />
        </Card>
        <Card title="Requests and errors per hour">
          <LineSeriesChart
            rows={hourly}
            x="hour"
            series={[
              { key: "requests", label: "Requests", color: "blue" },
              { key: "errors", label: "Errors", color: "red" },
            ]}
          />
        </Card>
      </Columns>
      <Card title="Spend by team (₹)">
        <BarSeriesChart
          rows={spend}
          x="team"
          series={[
            { key: "spend", label: "Spend", color: "orange" },
            { key: "saved", label: "Saved by cache", color: "blue" },
          ]}
        />
      </Card>
      <Card title="Top teams by spend">
        <Table
          head={[
            "Team",
            { label: "Requests", numeric: true },
            { label: "Error rate", numeric: true },
            { label: "p50", numeric: true },
            { label: "p95", numeric: true },
            { label: "Spend", numeric: true },
            { label: "Saved", numeric: true },
            { label: "Tokens in / out", numeric: true },
            { label: "Cache hits", numeric: true },
            { label: "Fallback", numeric: true },
            "",
          ]}
          empty={dashboard.teams.length === 0 && "No requests in this window yet."}
        >
          {dashboard.teams.map((team) => (
            <tr key={team.team_id}>
              <Td look={team.team_name ? "strong" : "mono"}>{team.team_name || team.team_id}</Td>
              <Td numeric>{formatCount(team.requests)}</Td>
              <Td numeric>{formatPercent(team.error_rate)}</Td>
              <Td numeric>{formatMs(team.p50_latency_ms)}</Td>
              <Td numeric>{formatMs(team.p95_latency_ms)}</Td>
              <Td numeric>{formatInr(team.spend_micro_inr)}</Td>
              <Td numeric>{formatInr(team.saved_micro_inr)}</Td>
              <Td numeric>
                {formatCount(team.prompt_tokens)} / {formatCount(team.completion_tokens)}
              </Td>
              <Td numeric>{formatPercent(team.cache_hit_rate)}</Td>
              <Td numeric>{formatPercent(team.fallback_rate)}</Td>
              <Td>
                <TextLink href={`/traces${query({ team: team.team_id, hours })}`}>Traces</TextLink>
              </Td>
            </tr>
          ))}
        </Table>
      </Card>
    </Stack>
  );
}
