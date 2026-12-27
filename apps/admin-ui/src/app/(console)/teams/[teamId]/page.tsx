import { notFound } from "next/navigation";

import { Card, Columns, PageHeader, Segmented, Stack, TextLink } from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import { one } from "@/lib/params";
import type { Deployment, Team } from "@/lib/types";

import { BudgetForm } from "./budget-form";
import { KeysPanel } from "./keys-panel";
import { RoutesEditor } from "./routes-editor";
import { TopicsForm } from "./topics-form";

const TABS = [
  { id: "keys", label: "API keys" },
  { id: "limits", label: "Limits" },
  { id: "models", label: "Models" },
] as const;

async function load(teamId: string): Promise<Team> {
  try {
    return await controlPlane<Team>(`/teams/${encodeURIComponent(teamId)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      notFound();
    }
    throw error;
  }
}

export default async function TeamPage({ params, searchParams }: PageProps<"/teams/[teamId]">) {
  const { teamId } = await params;
  const requested = one((await searchParams).tab);
  const tab = TABS.find(({ id }) => id === requested)?.id ?? "keys";
  const [team, { deployments }] = await Promise.all([
    load(teamId),
    controlPlane<{ deployments: Deployment[] }>("/deployments"),
  ]);

  return (
    <>
      <PageHeader
        title={team.name}
        description={
          <>
            Changes apply from the next request. See this team&apos;s{" "}
            <TextLink href={`/?team=${team.id}`}>dashboard</TextLink> or{" "}
            <TextLink href={`/traces?team=${team.id}`}>traces</TextLink>.
          </>
        }
        actions={
          <Segmented
            label="Settings"
            options={TABS.map(({ id, label }) => ({
              label,
              href: `/teams/${team.id}?tab=${id}`,
              current: id === tab,
            }))}
          />
        }
      />
      {tab === "keys" && (
        <Card title="API keys">
          <KeysPanel teamId={team.id} keys={team.keys} />
        </Card>
      )}
      {tab === "limits" && (
        <Columns count={2}>
          <Card title="Monthly budget">
            <BudgetForm teamId={team.id} budget={team.budget} />
          </Card>
          <Card title="Blocked topics">
            <TopicsForm teamId={team.id} topics={team.blocked_topics} />
          </Card>
        </Columns>
      )}
      {tab === "models" && (
        <Stack>
          <RoutesEditor teamId={team.id} routes={team.routes} deployments={deployments} />
        </Stack>
      )}
    </>
  );
}
