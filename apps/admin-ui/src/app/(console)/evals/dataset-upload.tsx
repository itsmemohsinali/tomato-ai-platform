"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";

const MAX_BYTES = 5_000_000;

export function DatasetUpload({ teamId }: { teamId: string }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file) {
      return;
    }
    if (file.size > MAX_BYTES) {
      setMessage({ tone: "error", text: "A dataset file can be at most 5 MB." });
      return;
    }
    setBusy(true);
    const outcome = await send<{ items: number }>(
      "POST",
      `/bff/cp/teams/${teamId}/datasets?name=${encodeURIComponent(name)}`,
      await file.text(),
      "application/x-ndjson",
    );
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    setMessage({ tone: "info", text: `Imported ${outcome.data.items} items.` });
    setName("");
    setFile(null);
    router.refresh();
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-stone-500">
        JSONL, one <code>{'{"variables": {...}, "expected": ..., "tags": [...]}'}</code> per line.
      </p>
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Name</span>
          <input
            required
            maxLength={64}
            pattern="[a-z0-9][a-z0-9\-]{0,63}"
            value={name}
            onChange={(e) => setName(e.target.value)}
            className={inputClass}
            placeholder="refund-cases"
          />
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">File</span>
          <input
            required
            type="file"
            accept=".jsonl,.ndjson,application/x-ndjson"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
            className="block w-full text-sm"
          />
        </label>
      </div>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <button type="submit" disabled={busy || !file} className={buttonClass}>
        Upload dataset
      </button>
    </form>
  );
}
