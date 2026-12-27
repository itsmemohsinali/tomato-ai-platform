"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useState } from "react";

import { SearchSelect, type Choice } from "@/components/ui";
import { send } from "@/lib/client";
import type { TeamName } from "@/lib/types";

async function searchTeams(text: string): Promise<Choice[]> {
  const outcome = await send<{ teams: TeamName[] }>(
    "GET",
    `/bff/cp/team-names?q=${encodeURIComponent(text)}`,
  );
  return outcome.ok ? outcome.data.teams : [];
}

/** Team selector that keeps its choice in the URL (`?team=`), so pages stay server-rendered. */
export function TeamPicker({
  teams,
  selected,
  allowAll = false,
}: {
  teams: TeamName[];
  selected: TeamName | undefined;
  allowAll?: boolean;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();

  function choose(team: Choice | undefined) {
    const next = new URLSearchParams(params.toString());
    if (team) {
      next.set("team", team.id);
    } else {
      next.delete("team");
    }
    next.delete("before");
    router.push(`${pathname}?${next.toString()}`);
  }

  return (
    <div className="w-56">
      <SearchSelect
        label="Team"
        selected={selected}
        choices={teams}
        emptyChoice={allowAll ? "All teams" : undefined}
        search={searchTeams}
        onChoose={choose}
      />
    </div>
  );
}

/** The team field of a filter form; the form submits the chosen team as `team`. */
export function TeamField({
  teams,
  selected,
}: {
  teams: TeamName[];
  selected: TeamName | undefined;
}) {
  const [team, setTeam] = useState<Choice | undefined>(selected);
  return (
    <>
      <input type="hidden" name="team" value={team?.id ?? ""} />
      <SearchSelect
        label="Team"
        selected={team}
        choices={teams}
        emptyChoice="All teams"
        search={searchTeams}
        onChoose={setTeam}
      />
    </>
  );
}
