import Link from "next/link";

import { TRACE_HEAD, TraceRow } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Card,
  PageHeader,
  Table,
  buttonClass,
  inputClass,
  secondaryButtonClass,
} from "@/components/ui";
import { analytics, controlPlane } from "@/lib/api";
import { boundedInt, one, query, uuidOrUndefined } from "@/lib/params";
import type { Team, TracePage } from "@/lib/types";

const STATUSES = ["ok", "client_error", "server_error"] as const;
const PAGE = 50;

export default async function TracesPage({ searchParams }: PageProps<"/traces">) {
  const params = await searchParams;
  const hours = boundedInt(params.hours, 24, 1, 720);
  const teamId = uuidOrUndefined(params.team);
  const route = (one(params.route) ?? "").slice(0, 64);
  const statusParam = one(params.status);
  const status = STATUSES.find((value) => value === statusParam);
  const before = (one(params.before) ?? "").slice(0, 100) || undefined;
  const [page, { teams }] = await Promise.all([
    analytics(() =>
      controlPlane<TracePage>(
        `/traces${query({ hours, team_id: teamId, route, status, before, limit: PAGE })}`,
      ),
    ),
    controlPlane<{ teams: Team[] }>("/teams"),
  ]);

  return (
    <>
      <PageHeader title="Traces" description="Every request through the gateway, newest first." />
      <Card>
        <form method="get" className="mb-4 grid gap-3 md:grid-cols-5">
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
            <span className="mb-1 block text-stone-500">Status</span>
            <select name="status" defaultValue={status ?? ""} className={inputClass}>
              <option value="">Any</option>
              <option value="ok">OK</option>
              <option value="client_error">4xx</option>
              <option value="server_error">5xx</option>
            </select>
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
            <Link href="/traces" className={secondaryButtonClass}>
              Reset
            </Link>
          </div>
        </form>
        {page === null ? (
          <AnalyticsUnavailable />
        ) : (
          <>
            <Table head={TRACE_HEAD} empty={page.traces.length === 0}>
              {page.traces.map((trace) => (
                <TraceRow key={trace.trace_id} trace={trace} />
              ))}
            </Table>
            <div className="mt-4 flex justify-end gap-2">
              {before && (
                <Link
                  href={`/traces${query({ hours, team: teamId, route, status })}`}
                  className={secondaryButtonClass}
                >
                  Newest
                </Link>
              )}
              {page.next_before && (
                <Link
                  href={`/traces${query({ hours, team: teamId, route, status, before: page.next_before })}`}
                  className={secondaryButtonClass}
                >
                  Older →
                </Link>
              )}
            </div>
          </>
        )}
      </Card>
    </>
  );
}
