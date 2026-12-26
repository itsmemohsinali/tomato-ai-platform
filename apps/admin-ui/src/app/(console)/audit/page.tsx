import Link from "next/link";

import { Card, PageHeader, Table, Td, secondaryButtonClass } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { uuidOrUndefined } from "@/lib/params";
import type { AuditPage } from "@/lib/types";

const PAGE = 50;

export default async function AuditLogPage({ searchParams }: PageProps<"/audit">) {
  const before = uuidOrUndefined((await searchParams).before);
  const page = await controlPlane<AuditPage>(
    `/audit?limit=${PAGE}${before ? `&before=${before}` : ""}`,
  );

  return (
    <>
      <PageHeader
        title="Audit log"
        description="Every admin change, written in the same transaction as the change itself."
      />
      <Card>
        <Table
          head={["Time", "Actor", "Action", "Target", "Details"]}
          empty={page.entries.length === 0}
        >
          {page.entries.map((entry) => (
            <tr key={entry.id}>
              <Td className="text-xs text-stone-500">{formatTime(entry.at)}</Td>
              <Td>{entry.actor}</Td>
              <Td className="font-mono text-xs">{entry.action}</Td>
              <Td className="text-xs">
                {entry.target_type} <span className="font-mono">{entry.target_id.slice(0, 8)}</span>
              </Td>
              <Td className="max-w-lg whitespace-normal break-all font-mono text-xs text-stone-600">
                {JSON.stringify(entry.details)}
              </Td>
            </tr>
          ))}
        </Table>
        <div className="mt-4 flex justify-end gap-2">
          {before && (
            <Link href="/audit" className={secondaryButtonClass}>
              Newest
            </Link>
          )}
          {page.next_before && (
            <Link href={`/audit?before=${page.next_before}`} className={secondaryButtonClass}>
              Older →
            </Link>
          )}
        </div>
      </Card>
    </>
  );
}
