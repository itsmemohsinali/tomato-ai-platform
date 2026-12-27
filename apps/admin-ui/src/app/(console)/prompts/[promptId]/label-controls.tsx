"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button, Field, FormMessage, Muted, Select, Stack, type Message } from "@/components/ui";
import { send } from "@/lib/client";

const COMMON_LABELS = ["production", "staging"];

export function LabelControls({
  promptId,
  labels,
  versions,
}: {
  promptId: string;
  labels: Record<string, number>;
  versions: number[];
}) {
  const router = useRouter();
  const names = Array.from(new Set([...COMMON_LABELS, ...Object.keys(labels)]));
  const [label, setLabel] = useState("production");
  const [version, setVersion] = useState(versions.at(-1) ?? 1);
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);

  if (versions.length === 0) {
    return <Muted>Add a version first.</Muted>;
  }

  async function move() {
    setBusy(true);
    const from = labels[label];
    const outcome = await send(
      "PUT",
      `/bff/cp/prompts/${promptId}/labels/${encodeURIComponent(label)}`,
      { version },
    );
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    const verb =
      from === undefined
        ? "set to"
        : version > from
          ? "promoted to"
          : version < from
            ? "rolled back to"
            : "kept at";
    setMessage({ tone: "info", text: `${label} ${verb} v${version}.` });
    router.refresh();
  }

  return (
    <Stack>
      <div className="flex flex-wrap items-end gap-3">
        <Field label="Label" className="w-52">
          <Select value={label} onChange={(e) => setLabel(e.target.value)}>
            {names.map((name) => (
              <option key={name} value={name}>
                {name}
                {labels[name] !== undefined ? ` (now v${labels[name]})` : ""}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Version" className="w-28">
          <Select value={version} onChange={(e) => setVersion(Number(e.target.value))}>
            {[...versions].reverse().map((number) => (
              <option key={number} value={number}>
                v{number}
              </option>
            ))}
          </Select>
        </Field>
        <Button busy={busy} disabled={labels[label] === version} onClick={move}>
          Point {label} at v{version}
        </Button>
      </div>
      <FormMessage message={message} />
    </Stack>
  );
}
