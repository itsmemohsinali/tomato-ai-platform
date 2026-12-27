import { Badge } from "@/components/ui";

export function RunStatus({ status }: { status: string }) {
  return (
    <Badge tone={status === "done" ? "success" : status === "running" ? "warning" : "neutral"}>
      {status}
    </Badge>
  );
}
