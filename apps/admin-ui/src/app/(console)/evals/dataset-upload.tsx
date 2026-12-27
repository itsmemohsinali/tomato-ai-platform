"use client";

import { Upload } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  Button,
  Columns,
  Field,
  FileInput,
  FormMessage,
  Input,
  Muted,
  type Message,
} from "@/components/ui";
import { send } from "@/lib/client";

const MAX_BYTES = 5_000_000;

export function DatasetUpload({ teamId }: { teamId: string }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [message, setMessage] = useState<Message | null>(null);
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
      <Muted>
        JSONL, one <code>{'{"variables": {...}, "expected": ..., "tags": [...]}'}</code> per line.
      </Muted>
      <Columns count={2}>
        <Field label="Name">
          <Input
            required
            maxLength={64}
            pattern="[a-z0-9][a-z0-9\-]{0,63}"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="refund-cases"
          />
        </Field>
        <Field label="File">
          <FileInput
            required
            accept=".jsonl,.ndjson,application/x-ndjson"
            onChange={(e) => setFile(e.target.files?.[0] ?? null)}
          />
        </Field>
      </Columns>
      <FormMessage message={message} />
      <Button type="submit" busy={busy} disabled={!file} icon={Upload}>
        Upload dataset
      </Button>
    </form>
  );
}
