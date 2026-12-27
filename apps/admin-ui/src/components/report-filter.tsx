import type { ReactNode } from "react";

import { Button, ButtonLink, Card, Field, FormRow, Input, Select } from "@/components/ui";

/** The filter row of a report page; it submits to the page itself, so the URL holds the choice. */
export function ReportFilter({
  teams,
  teamId,
  route,
  hours,
  resetHref,
  children,
}: {
  teams: { id: string; name: string }[];
  teamId: string | undefined;
  route: string;
  hours: number;
  resetHref: string;
  children?: ReactNode;
}) {
  return (
    <Card>
      <FormRow method="get">
        <Field label="Team" className="min-w-44 flex-1">
          <Select name="team" defaultValue={teamId ?? ""}>
            <option value="">All teams</option>
            {teams.map((team) => (
              <option key={team.id} value={team.id}>
                {team.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Route" className="min-w-36 flex-1">
          <Input name="route" defaultValue={route} maxLength={64} placeholder="any" />
        </Field>
        {children}
        <Field label="Window (hours)" className="w-32">
          <Input name="hours" type="number" min={1} max={720} defaultValue={hours} />
        </Field>
        <div className="flex gap-2">
          <Button type="submit">Filter</Button>
          <ButtonLink href={resetHref}>Reset</ButtonLink>
        </div>
      </FormRow>
    </Card>
  );
}
