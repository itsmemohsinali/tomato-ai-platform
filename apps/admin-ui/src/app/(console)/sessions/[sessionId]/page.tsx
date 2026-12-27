import { Activity, Hash, IndianRupee, Timer } from "lucide-react";
import { notFound } from "next/navigation";

import { AttemptList, CacheBadge } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Columns,
  Mono,
  Muted,
  PageHeader,
  Stack,
  StatCard,
  StatusBadge,
  TextLink,
} from "@/components/ui";
import { ApiError, analytics, controlPlane } from "@/lib/api";
import { formatInr, formatMs, formatTime } from "@/lib/format";
import { query, uuidOrUndefined } from "@/lib/params";
import type { SessionView } from "@/lib/types";

async function load(sessionId: string, teamId: string | undefined): Promise<SessionView | null> {
  try {
    return await analytics(() =>
      controlPlane<SessionView>(
        `/sessions/${encodeURIComponent(sessionId)}${query({ team_id: teamId })}`,
      ),
    );
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      notFound();
    }
    throw error;
  }
}

export default async function SessionPage({
  params,
  searchParams,
}: PageProps<"/sessions/[sessionId]">) {
  const { sessionId } = await params;
  const teamId = uuidOrUndefined((await searchParams).team);
  const session = await load(sessionId, teamId);
  if (session === null) {
    return (
      <>
        <PageHeader title="Session" />
        <AnalyticsUnavailable />
      </>
    );
  }

  return (
    <>
      <PageHeader
        title="Session"
        description={
          <>
            <Mono>{session.session_id}</Mono> · {formatTime(session.first_at)} →{" "}
            {formatTime(session.last_at)}
          </>
        }
      />
      <Stack>
        <Columns count={4}>
          <StatCard label="LLM calls" icon={Activity} tone="purple" value={session.calls} />
          <StatCard
            label="Cost"
            icon={IndianRupee}
            tone="orange"
            value={formatInr(session.cost_micro_inr)}
          />
          <StatCard label="Tokens" icon={Hash} tone="blue" value={session.tokens} />
          <StatCard
            label="Time in LLM calls"
            icon={Timer}
            tone="green"
            value={formatMs(session.latency_ms)}
          />
        </Columns>
        {session.steps.length < session.calls && (
          <Muted>Showing the first {session.steps.length} calls.</Muted>
        )}
        <ol className="space-y-3">
          {session.steps.map((step, index) => (
            <li key={step.trace_id}>
              <Card
                title={`Step ${index + 1} · ${step.route}`}
                actions={
                  <TextLink href={`/traces/${encodeURIComponent(step.trace_id)}`}>
                    View trace
                  </TextLink>
                }
              >
                <div className="mb-3 flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="text-ink-muted">{formatTime(step.ts)}</span>
                  <StatusBadge code={step.status_code} />
                  <span>
                    {step.served_provider ? `${step.served_provider} · ${step.served_model}` : "—"}
                  </span>
                  {step.fallback_used && <Badge tone="warning">fallback</Badge>}
                  <CacheBadge cache={step.cache} />
                  <span>{formatMs(step.latency_ms)}</span>
                  <span>{formatInr(step.cost_micro_inr)}</span>
                  {step.prompt_name && (
                    <Badge tone="accent">
                      {step.prompt_name} v{step.prompt_version}
                    </Badge>
                  )}
                </div>
                <AttemptList attempts={step.attempts} />
              </Card>
            </li>
          ))}
        </ol>
      </Stack>
    </>
  );
}
