import { TeamPicker } from "@/components/team-picker";
import { Badge, Card, Notice, PageHeader, Stack, Table, Td, TextLink } from "@/components/ui";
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
        <Stack>
          <Card title="New prompt">
            <NewPromptForm teamId={teamId} />
          </Card>
          <Card title="Prompts of this team">
            <Table
              head={["Name", "Description", "Latest", "Labels", "Created", ""]}
              empty={prompts.length === 0 && "No prompts yet. Create the first one above."}
            >
              {prompts.map((prompt) => (
                <tr key={prompt.id}>
                  <Td look="strong">{prompt.name}</Td>
                  <Td look="muted" title={prompt.description} className="max-w-xs truncate">
                    {prompt.description || "—"}
                  </Td>
                  <Td>{prompt.latest_version ? `v${prompt.latest_version}` : "no versions"}</Td>
                  <Td>
                    <div className="flex gap-1">
                      {Object.entries(prompt.labels).map(([label, version]) => (
                        <Badge key={label} tone={label === "production" ? "accent" : "neutral"}>
                          {label} → v{version}
                        </Badge>
                      ))}
                    </div>
                  </Td>
                  <Td look="muted">{formatTime(prompt.created_at)}</Td>
                  <Td>
                    <TextLink href={`/prompts/${prompt.id}`}>Open</TextLink>
                  </Td>
                </tr>
              ))}
            </Table>
          </Card>
        </Stack>
      )}
    </>
  );
}
