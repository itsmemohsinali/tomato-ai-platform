import { ReportFilter } from "@/components/report-filter";
import { TraceTable } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Card,
  Field,
  PageHeader,
  Pager,
  Select,
  Stack,
} from "@/components/ui";
import { analytics, controlPlane, teamChoices } from "@/lib/api";
import { boundedInt, one, pageNumber, query, uuidOrUndefined } from "@/lib/params";
import type { TracePage } from "@/lib/types";

const STATUSES = ["ok", "client_error", "server_error"] as const;
const PAGE = 50;

export default async function TracesPage({ searchParams }: PageProps<"/traces">) {
  const params = await searchParams;
  const hours = boundedInt(params.hours, 24, 1, 720);
  const teamId = uuidOrUndefined(params.team);
  const route = (one(params.route) ?? "").slice(0, 64);
  const statusParam = one(params.status);
  const status = STATUSES.find((value) => value === statusParam);
  const page = pageNumber(params.page);
  const [found, { teams, selected }] = await Promise.all([
    analytics(() =>
      controlPlane<TracePage>(
        `/traces${query({ hours, team_id: teamId, route, status, page, limit: PAGE })}`,
      ),
    ),
    teamChoices(teamId),
  ]);

  return (
    <>
      <PageHeader title="Traces" description="Every request through the gateway, newest first." />
      <Stack>
        <ReportFilter teams={teams} team={selected} route={route} hours={hours} resetHref="/traces">
          <Field label="Status" className="min-w-28 flex-1">
            <Select name="status" defaultValue={status ?? ""}>
              <option value="">Any</option>
              <option value="ok">OK</option>
              <option value="client_error">4xx</option>
              <option value="server_error">5xx</option>
            </Select>
          </Field>
        </ReportFilter>
        {found === null ? (
          <AnalyticsUnavailable />
        ) : (
          <Card title="Requests">
            <TraceTable traces={found.traces} />
            <Pager
              page={page}
              size={PAGE}
              total={found.total}
              href={(number) =>
                `/traces${query({ hours, team: teamId, route, status, page: number })}`
              }
            />
          </Card>
        )}
      </Stack>
    </>
  );
}
