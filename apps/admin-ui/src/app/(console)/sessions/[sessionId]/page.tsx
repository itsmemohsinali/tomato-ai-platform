import { notFound } from "next/navigation";

import { AttemptList, CacheBadge } from "@/components/trace-bits";
import {
  AnalyticsUnavailable,
  Badge,
  Card,
  Mono,
  PageHeader,
  Stat,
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
      <div className="mb-6 grid grid-cols-2 gap-4 md:grid-cols-4">
        <Stat label="LLM calls" value={session.calls} />
        <Stat label="Cost" value={formatInr(session.cost_micro_inr)} />
        <Stat label="Tokens" value={session.tokens} />
        <Stat label="Time in LLM calls" value={formatMs(session.latency_ms)} />
      </div>
      {session.steps.length < session.calls && (
        <p className="mb-4 text-sm text-stone-500">
          Showing the first {session.steps.length} calls.
        </p>
      )}
      <ol className="space-y-4">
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
              <div className="mb-3 flex flex-wrap items-center gap-3 text-sm">
                <span className="text-stone-500">{formatTime(step.ts)}</span>
                <StatusBadge code={step.status_code} />
                <span>
                  {step.served_provider ? `${step.served_provider} · ${step.served_model}` : "—"}
                </span>
                {step.fallback_used && <Badge tone="warn">fallback</Badge>}
                <CacheBadge cache={step.cache} />
                <span className="tabular-nums">{formatMs(step.latency_ms)}</span>
                <span className="tabular-nums">{formatInr(step.cost_micro_inr)}</span>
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
    </>
  );
}
