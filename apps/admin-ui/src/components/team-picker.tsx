"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { Select } from "@/components/ui";

/** Team selector that keeps its choice in the URL (`?team=`), so pages stay server-rendered. */
export function TeamPicker({
  teams,
  selected,
  allowAll = false,
}: {
  teams: { id: string; name: string }[];
  selected: string | undefined;
  allowAll?: boolean;
}) {
  const router = useRouter();
  const pathname = usePathname();
  const params = useSearchParams();

  function choose(teamId: string) {
    const next = new URLSearchParams(params.toString());
    if (teamId) {
      next.set("team", teamId);
    } else {
      next.delete("team");
    }
    next.delete("before");
    router.push(`${pathname}?${next.toString()}`);
  }

  return (
    <div className="w-56">
      <Select
        aria-label="Team"
        value={selected ?? ""}
        onChange={(event) => choose(event.target.value)}
      >
        {allowAll && <option value="">All teams</option>}
        {!allowAll && !selected && <option value="">Choose a team…</option>}
        {teams.map((team) => (
          <option key={team.id} value={team.id}>
            {team.name}
          </option>
        ))}
      </Select>
    </div>
  );
}
