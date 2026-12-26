"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";
import type { PromptDetail } from "@/lib/types";

export function NewPromptForm({ teamId }: { teamId: string }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const outcome = await send<PromptDetail>("POST", `/bff/cp/teams/${teamId}/prompts`, {
      name,
      description,
    });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    router.push(`/prompts/${outcome.data.id}`);
  }

  return (
    <form onSubmit={submit} className="grid gap-3 md:grid-cols-[1fr_2fr_auto] md:items-end">
      <label className="text-sm">
        <span className="mb-1 block text-stone-500">Name</span>
        <input
          required
          maxLength={64}
          pattern="[a-z0-9][a-z0-9\-]{0,63}"
          title="lower-case letters, digits and -"
          value={name}
          onChange={(e) => setName(e.target.value)}
          className={inputClass}
          placeholder="refund-decision"
        />
      </label>
      <label className="text-sm">
        <span className="mb-1 block text-stone-500">Description</span>
        <input
          maxLength={500}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          className={inputClass}
        />
      </label>
      <button type="submit" disabled={busy} className={buttonClass}>
        Create
      </button>
      {error && (
        <div className="md:col-span-3">
          <Notice tone="error">{error}</Notice>
        </div>
      )}
    </form>
  );
}
