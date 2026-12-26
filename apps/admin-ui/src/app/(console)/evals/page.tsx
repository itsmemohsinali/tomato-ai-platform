import { TeamPicker } from "@/components/team-picker";
import { RunStatus } from "@/components/run-status";
import { Card, Notice, PageHeader, Table, Td, TextLink } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { uuidOrUndefined } from "@/lib/params";
import type { Dataset, Deployment, EvalRun, PromptSummary, Team } from "@/lib/types";

import { DatasetUpload } from "./dataset-upload";
import { NewRunForm } from "./new-run-form";

export default async function EvalsPage({ searchParams }: PageProps<"/evals">) {
  const { teams } = await controlPlane<{ teams: Team[] }>("/teams");
  const requested = uuidOrUndefined((await searchParams).team);
  const teamId = teams.some((team) => team.id === requested) ? requested : teams[0]?.id;
  if (!teamId) {
    return (
      <>
        <PageHeader title="Evals" />
        <Notice>Create a team first.</Notice>
      </>
    );
  }
  const [{ datasets }, { runs }, { prompts }, { deployments }] = await Promise.all([
    controlPlane<{ datasets: Dataset[] }>(`/teams/${teamId}/datasets`),
    controlPlane<{ runs: EvalRun[] }>(`/teams/${teamId}/eval-runs?limit=50`),
    controlPlane<{ prompts: PromptSummary[] }>(`/teams/${teamId}/prompts`),
    controlPlane<{ deployments: Deployment[] }>("/deployments"),
  ]);
  const datasetNames = new Map(datasets.map((dataset) => [dataset.id, dataset.name]));

  return (
    <>
      <PageHeader
        title="Evals"
        description="Run a dataset through prompt versions × models via the gateway, then compare."
        actions={<TeamPicker teams={teams} selected={teamId} />}
      />
      <div className="space-y-6">
        <Card title="Runs">
          <Table
            head={["Created", "Prompt", "Dataset", "Status", "Results", "Finished", ""]}
            empty={runs.length === 0}
          >
            {runs.map((run) => (
              <tr key={run.id}>
                <Td className="text-xs text-stone-500">{formatTime(run.created_at)}</Td>
                <Td className="font-medium">{run.prompt_name}</Td>
                <Td>{datasetNames.get(run.dataset_id) ?? "—"}</Td>
                <Td>
                  <RunStatus status={run.status} />
                </Td>
                <Td className="tabular-nums">{run.expected_results}</Td>
                <Td className="text-xs text-stone-500">{formatTime(run.finished_at)}</Td>
                <Td>
                  <TextLink href={`/evals/${run.id}`}>Report</TextLink>
                </Td>
              </tr>
            ))}
          </Table>
        </Card>
        <div className="grid gap-6 lg:grid-cols-2">
          <Card title="New run">
            <NewRunForm
              datasets={datasets}
              prompts={prompts.filter((prompt) => prompt.latest_version !== null)}
              deployments={deployments}
            />
          </Card>
          <Card title="Datasets">
            <Table head={["Name", "Items", "Imported"]} empty={datasets.length === 0}>
              {datasets.map((dataset) => (
                <tr key={dataset.id}>
                  <Td className="font-medium">{dataset.name}</Td>
                  <Td className="tabular-nums">{dataset.items}</Td>
                  <Td className="text-xs text-stone-500">{formatTime(dataset.created_at)}</Td>
                </tr>
              ))}
            </Table>
            <div className="mt-4 border-t border-stone-100 pt-4">
              <DatasetUpload teamId={teamId} />
            </div>
          </Card>
        </div>
      </div>
    </>
  );
}
