import { TeamPicker } from "@/components/team-picker";
import { RunStatus } from "@/components/run-status";
import { Card, Columns, Notice, PageHeader, Stack, Table, Td, TextLink } from "@/components/ui";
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
      <Stack>
        <Card title="Runs">
          <Table
            head={[
              "Created",
              "Prompt",
              "Dataset",
              "Status",
              { label: "Results", numeric: true },
              "Finished",
              "",
            ]}
            empty={runs.length === 0 && "No runs yet. Start one below."}
          >
            {runs.map((run) => (
              <tr key={run.id}>
                <Td look="muted">{formatTime(run.created_at)}</Td>
                <Td look="strong">{run.prompt_name}</Td>
                <Td>{datasetNames.get(run.dataset_id) ?? "—"}</Td>
                <Td>
                  <RunStatus status={run.status} />
                </Td>
                <Td numeric>{run.expected_results}</Td>
                <Td look="muted">{formatTime(run.finished_at)}</Td>
                <Td>
                  <TextLink href={`/evals/${run.id}`}>Report</TextLink>
                </Td>
              </tr>
            ))}
          </Table>
        </Card>
        <Columns count={2}>
          <Card title="New run">
            <NewRunForm
              datasets={datasets}
              prompts={prompts.filter((prompt) => prompt.latest_version !== null)}
              deployments={deployments}
            />
          </Card>
          <Card title="Datasets">
            <Stack>
              <DatasetUpload teamId={teamId} />
              <Table
                head={["Name", { label: "Items", numeric: true }, "Imported"]}
                empty={datasets.length === 0 && "No datasets yet. Upload one above."}
              >
                {datasets.map((dataset) => (
                  <tr key={dataset.id}>
                    <Td look="strong">{dataset.name}</Td>
                    <Td numeric>{dataset.items}</Td>
                    <Td look="muted">{formatTime(dataset.created_at)}</Td>
                  </tr>
                ))}
              </Table>
            </Stack>
          </Card>
        </Columns>
      </Stack>
    </>
  );
}
