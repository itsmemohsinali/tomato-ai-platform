import { Card, Mono, PageHeader, Pager, Table, Td } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { formatTime } from "@/lib/format";
import { pageNumber, query } from "@/lib/params";
import type { AuditPage } from "@/lib/types";

const PAGE = 25;

export default async function AuditLogPage({ searchParams }: PageProps<"/audit">) {
  const page = pageNumber((await searchParams).page);
  const { entries, total } = await controlPlane<AuditPage>(`/audit${query({ limit: PAGE, page })}`);

  return (
    <>
      <PageHeader
        title="Audit log"
        description="Every admin change, written in the same transaction as the change itself."
      />
      <Card>
        <Table
          head={["Time", "Actor", "Action", "Target", "Details"]}
          empty={entries.length === 0 && "No changes recorded yet."}
        >
          {entries.map((entry) => (
            <tr key={entry.id}>
              <Td look="muted">{formatTime(entry.at)}</Td>
              <Td>{entry.actor}</Td>
              <Td look="mono">{entry.action}</Td>
              <Td>
                {entry.target_type} <Mono>{entry.target_id.slice(0, 8)}</Mono>
              </Td>
              <Td look="mono" wrap>
                {JSON.stringify(entry.details)}
              </Td>
            </tr>
          ))}
        </Table>
        <Pager page={page} size={PAGE} total={total} href={(number) => `/audit?page=${number}`} />
      </Card>
    </>
  );
}
