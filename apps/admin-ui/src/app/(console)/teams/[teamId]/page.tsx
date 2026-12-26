import { notFound } from "next/navigation";

import { Card, Mono, PageHeader, TextLink } from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import type { Deployment, Team } from "@/lib/types";

import { BudgetForm } from "./budget-form";
import { KeysPanel } from "./keys-panel";
import { RoutesEditor } from "./routes-editor";
import { TopicsForm } from "./topics-form";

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

export default async function TeamPage({ params }: PageProps<"/teams/[teamId]">) {
  const { teamId } = await params;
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
            <Mono>{team.id}</Mono> · <TextLink href={`/?team=${team.id}`}>Dashboard</TextLink> ·{" "}
            <TextLink href={`/traces?team=${team.id}`}>Traces</TextLink> · changes reach the gateway
            on its next request
          </>
        }
      />
      <div className="space-y-6">
        <Card title="API keys">
          <KeysPanel teamId={team.id} keys={team.keys} />
        </Card>
        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="Monthly budget">
            <BudgetForm teamId={team.id} budget={team.budget} />
          </Card>
          <Card title="Blocked topics">
            <TopicsForm teamId={team.id} topics={team.blocked_topics} />
          </Card>
        </div>
        <Card title="Routes">
          <RoutesEditor
            teamId={team.id}
            routes={team.routes}
            deployments={deployments.map((d) => d.id)}
          />
        </Card>
      </div>
    </>
  );
}
