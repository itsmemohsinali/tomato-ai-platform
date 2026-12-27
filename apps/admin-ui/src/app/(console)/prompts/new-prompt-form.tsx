"use client";

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Field, FormRow, Input, Notice, Stack } from "@/components/ui";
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
    <Stack>
      <FormRow onSubmit={submit}>
        <Field label="Name" className="min-w-52 flex-1">
          <Input
            required
            maxLength={64}
            pattern="[a-z0-9][a-z0-9\-]{0,63}"
            title="lower-case letters, digits and -"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="refund-decision"
          />
        </Field>
        <Field label="Description" className="min-w-52 flex-2">
          <Input
            maxLength={500}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </Field>
        <Button type="submit" busy={busy} icon={Plus}>
          Create
        </Button>
      </FormRow>
      {error && <Notice tone="error">{error}</Notice>}
    </Stack>
  );
}
