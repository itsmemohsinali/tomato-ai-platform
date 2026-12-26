import { TeamPicker } from "@/components/team-picker";
import { Badge, Card, Notice, PageHeader, Table, Td, TextLink } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { uuidOrUndefined } from "@/lib/params";
import type { PromptSummary, Team } from "@/lib/types";

import { NewPromptForm } from "./new-prompt-form";

export default async function PromptsPage({ searchParams }: PageProps<"/prompts">) {
  const { teams } = await controlPlane<{ teams: Team[] }>("/teams");
  const requested = uuidOrUndefined((await searchParams).team);
  const teamId = teams.some((team) => team.id === requested) ? requested : teams[0]?.id;
  const prompts = teamId
    ? (await controlPlane<{ prompts: PromptSummary[] }>(`/teams/${teamId}/prompts`)).prompts
    : [];

  return (
    <>
      <PageHeader
        title="Prompts"
        description="Versioned prompts. Requests pick one with X-Tomato-Prompt: name@label."
        actions={<TeamPicker teams={teams} selected={teamId} />}
      />
      {!teamId ? (
        <Notice>Create a team first.</Notice>
      ) : (
        <div className="space-y-6">
          <Card title="Prompts of this team">
            <Table
              head={["Name", "Description", "Latest", "Labels", "Created", ""]}
              empty={prompts.length === 0}
            >
              {prompts.map((prompt) => (
                <tr key={prompt.id}>
                  <Td className="font-medium">{prompt.name}</Td>
                  <Td className="max-w-xs truncate text-stone-600">{prompt.description || "—"}</Td>
                  <Td>{prompt.latest_version ? `v${prompt.latest_version}` : "no versions"}</Td>
                  <Td>
                    <div className="flex flex-wrap gap-1">
                      {Object.entries(prompt.labels).map(([label, version]) => (
                        <Badge key={label} tone={label === "production" ? "accent" : "neutral"}>
                          {label} → v{version}
                        </Badge>
                      ))}
                    </div>
                  </Td>
                  <Td className="text-xs text-stone-500">{formatTime(prompt.created_at)}</Td>
                  <Td>
                    <TextLink href={`/prompts/${prompt.id}`}>Open</TextLink>
                  </Td>
                </tr>
              ))}
            </Table>
          </Card>
          <Card title="New prompt">
            <NewPromptForm teamId={teamId} />
          </Card>
        </div>
      )}
    </>
  );
}
