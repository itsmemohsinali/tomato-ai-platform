import { Badge, Card, PageHeader, Stack, Table, Td, TextLink } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatInr } from "@/lib/format";
import type { Team } from "@/lib/types";

import { NewTeamForm } from "./new-team-form";

export default async function TeamsPage() {
  const { teams } = await controlPlane<{ teams: Team[] }>("/teams");
  const sorted = [...teams].sort((a, b) => a.name.localeCompare(b.name));

  return (
    <>
      <PageHeader
        title="Teams & keys"
        description="Each team gets its own API keys, budget, limits and routes."
      />
      <Stack>
        <Card title="New team">
          <NewTeamForm />
        </Card>
        <Card title="Teams">
          <Table
            head={[
              "Team",
              { label: "Monthly budget", numeric: true },
              "Keys",
              "Routes",
              { label: "Blocked topics", numeric: true },
              "",
            ]}
            empty={sorted.length === 0 && "No teams yet. Create the first one above."}
          >
            {sorted.map((team) => {
              const activeKeys = team.keys.filter((key) => !key.revoked_at).length;
              return (
                <tr key={team.id}>
                  <Td look="strong">
                    <span className="inline-flex items-center gap-2">
                      {team.name} {!team.is_active && <Badge tone="danger">inactive</Badge>}
                    </span>
                  </Td>
                  <Td numeric>
                    <span className="inline-flex items-center gap-2">
                      {team.budget?.strict && <Badge tone="warning">strict</Badge>}
                      {team.budget?.limit_micro_inr != null
                        ? formatInr(team.budget.limit_micro_inr)
                        : team.budget
                          ? "tokens only"
                          : "none"}
                    </span>
                  </Td>
                  <Td>
                    {activeKeys} active
                    {team.keys.length > activeKeys
                      ? `, ${team.keys.length - activeKeys} revoked`
                      : ""}
                  </Td>
                  <Td>{Object.keys(team.routes).join(", ")}</Td>
                  <Td numeric>{team.blocked_topics.length || "—"}</Td>
                  <Td>
                    <TextLink href={`/teams/${team.id}`}>Manage</TextLink>
                  </Td>
                </tr>
              );
            })}
          </Table>
        </Card>
      </Stack>
    </>
  );
}
