"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";
import type { PromptVersion } from "@/lib/types";

const EXAMPLE = {
  messages: [
    { role: "system", content: "You are a helpful assistant for {{brand}}." },
    { role: "user", content: "{{question}}" },
  ],
  variables_schema: {
    type: "object",
    properties: { brand: { type: "string" }, question: { type: "string" } },
    required: ["brand", "question"],
  },
  temperature: 0.2,
  response_format: null,
};

function draftFrom(latest: PromptVersion | null): string {
  if (!latest) {
    return JSON.stringify(EXAMPLE, null, 2);
  }
  const { messages, variables_schema, temperature, response_format } = latest;
  return JSON.stringify({ messages, variables_schema, temperature, response_format }, null, 2);
}

export function NewVersionForm({
  promptId,
  latest,
}: {
  promptId: string;
  latest: PromptVersion | null;
}) {
  const router = useRouter();
  const [draft, setDraft] = useState(() => draftFrom(latest));
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    let body: unknown;
    try {
      body = JSON.parse(draft);
    } catch {
      setMessage({ tone: "error", text: "This is not valid JSON." });
      return;
    }
    setBusy(true);
    const outcome = await send("POST", `/bff/cp/prompts/${promptId}/versions`, body);
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    setMessage({ tone: "info", text: "Version saved. Point a label at it to serve it." });
    router.refresh();
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <p className="text-sm text-stone-500">
        Versions are immutable. Starts from the latest version; the server validates the messages,
        the <code>{"{{variables}}"}</code> against the schema, and refuses an unchanged copy.
      </p>
      <label htmlFor="version-json" className="sr-only">
        Version JSON
      </label>
      <textarea
        id="version-json"
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        rows={18}
        spellCheck={false}
        className={`${inputClass} font-mono text-xs`}
      />
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <button type="submit" disabled={busy} className={buttonClass}>
        Save as new version
      </button>
    </form>
  );
}
