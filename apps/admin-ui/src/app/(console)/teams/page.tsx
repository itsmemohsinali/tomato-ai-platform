import { Badge, Card, PageHeader, Table, Td, TextLink } from "@/components/ui";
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
      <div className="space-y-6">
        <Card title="Teams">
          <Table
            head={["Team", "Monthly budget", "Keys", "Routes", "Blocked topics", ""]}
            empty={sorted.length === 0}
          >
            {sorted.map((team) => {
              const activeKeys = team.keys.filter((key) => !key.revoked_at).length;
              return (
                <tr key={team.id}>
                  <Td className="font-medium">
                    {team.name} {!team.is_active && <Badge tone="bad">inactive</Badge>}
                  </Td>
                  <Td className="tabular-nums">
                    {team.budget?.limit_micro_inr != null
                      ? formatInr(team.budget.limit_micro_inr)
                      : team.budget
                        ? "tokens only"
                        : "none"}
                    {team.budget?.strict && (
                      <span className="ml-1">
                        <Badge tone="warn">strict</Badge>
                      </span>
                    )}
                  </Td>
                  <Td className="tabular-nums">
                    {activeKeys} active
                    {team.keys.length > activeKeys
                      ? `, ${team.keys.length - activeKeys} revoked`
                      : ""}
                  </Td>
                  <Td>{Object.keys(team.routes).join(", ")}</Td>
                  <Td>{team.blocked_topics.length || "—"}</Td>
                  <Td>
                    <TextLink href={`/teams/${team.id}`}>Manage</TextLink>
                  </Td>
                </tr>
              );
            })}
          </Table>
        </Card>
        <Card title="New team">
          <NewTeamForm />
        </Card>
      </div>
    </>
  );
}
