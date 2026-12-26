"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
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
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  if (versions.length === 0) {
    return <p className="text-sm text-stone-500">Add a version first.</p>;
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
    <div className="space-y-3">
      <div className="flex flex-wrap items-end gap-3">
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Label</span>
          <select
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            className={`${inputClass} w-44`}
          >
            {names.map((name) => (
              <option key={name} value={name}>
                {name}
                {labels[name] !== undefined ? ` (now v${labels[name]})` : ""}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Version</span>
          <select
            value={version}
            onChange={(e) => setVersion(Number(e.target.value))}
            className={`${inputClass} w-28`}
          >
            {[...versions].reverse().map((number) => (
              <option key={number} value={number}>
                v{number}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          disabled={busy || labels[label] === version}
          onClick={move}
          className={buttonClass}
        >
          Point {label} at v{version}
        </button>
      </div>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
    </div>
  );
}
