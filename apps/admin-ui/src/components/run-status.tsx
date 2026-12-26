import { Badge } from "@/components/ui";

export function RunStatus({ status }: { status: string }) {
  return (
    <Badge tone={status === "done" ? "good" : status === "running" ? "accent" : "neutral"}>
      {status}
    </Badge>
  );
}
