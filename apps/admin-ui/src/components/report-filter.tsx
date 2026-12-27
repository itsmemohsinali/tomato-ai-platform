import type { ReactNode } from "react";

import { TeamField } from "@/components/team-picker";
import { Button, ButtonLink, Card, Field, FormRow, Input } from "@/components/ui";
import type { TeamName } from "@/lib/types";

/** The filter row of a report page; it submits to the page itself, so the URL holds the choice. */
export function ReportFilter({
  teams,
  team,
  route,
  hours,
  resetHref,
  children,
}: {
  teams: TeamName[];
  team: TeamName | undefined;
  route: string;
  hours: number;
  resetHref: string;
  children?: ReactNode;
}) {
  return (
    <Card>
      <FormRow method="get">
        <Field label="Team" className="min-w-44 flex-1">
          <TeamField key={team?.id ?? "all"} teams={teams} selected={team} />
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
