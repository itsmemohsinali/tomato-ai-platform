import {
  Badge,
  Button,
  ButtonLink,
  Card,
  Input,
  PageHeader,
  Pager,
  RowLink,
  Stack,
  Table,
  Td,
} from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatCount, formatInr } from "@/lib/format";
import { one, pageNumber, query } from "@/lib/params";
import type { BudgetPolicy, TeamPage } from "@/lib/types";

import { NewTeamForm } from "./new-team-form";

const PAGE = 10;

function budgetText(budget: BudgetPolicy | null): string {
  if (budget?.limit_micro_inr != null) {
    return formatInr(budget.limit_micro_inr);
  }
  return budget?.limit_tokens != null ? `${formatCount(budget.limit_tokens)} tokens` : "no limit";
}

export default async function TeamsPage({ searchParams }: PageProps<"/teams">) {
  const params = await searchParams;
  const search = (one(params.q) ?? "").trim().slice(0, 200);
  const page = pageNumber(params.page);
  const { teams, total } = await controlPlane<TeamPage>(
    `/teams${query({ limit: PAGE, q: search, page })}`,
  );

  return (
    <>
      <PageHeader
        title="Teams & keys"
        description="Each team gets its own API keys, budget and settings."
      />
      <Stack>
        <Card title="New team">
          <NewTeamForm />
        </Card>
        <Card
          title="Teams"
          actions={
            <form method="get" className="flex gap-2">
              <Input
                key={search}
                type="search"
                name="q"
                aria-label="Search teams"
                placeholder="Search teams"
                defaultValue={search}
                maxLength={200}
                className="max-w-52 min-w-0"
              />
              <Button type="submit" variant="secondary">
                Search
              </Button>
              {search && <ButtonLink href="/teams">Clear</ButtonLink>}
            </form>
          }
        >
          <Table
            head={["Team", { label: "Monthly budget", numeric: true }, "Keys", "Routes"]}
            empty={
              teams.length === 0 &&
              (search
                ? "No team has this in its name."
                : "No teams yet. Create the first one above.")
            }
          >
            {teams.map((team) => (
              <tr key={team.id}>
                <Td look="strong">
                  <span className="inline-flex items-center gap-2">
                    <RowLink href={`/teams/${team.id}`}>{team.name}</RowLink>{" "}
                    {!team.is_active && <Badge tone="danger">inactive</Badge>}
                  </span>
                </Td>
                <Td numeric>{budgetText(team.budget)}</Td>
                <Td>{team.keys.filter((key) => !key.revoked_at).length} active</Td>
                <Td>{Object.keys(team.routes).join(", ")}</Td>
              </tr>
            ))}
          </Table>
          <Pager
            page={page}
            size={PAGE}
            total={total}
            href={(number) => `/teams${query({ q: search, page: number })}`}
          />
        </Card>
      </Stack>
    </>
  );
}
