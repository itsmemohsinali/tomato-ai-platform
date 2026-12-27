"use client";

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IssuedKeyPanel } from "@/components/issued-key";
import { Button, Field, FormRow, Input, Notice, Stack } from "@/components/ui";
import { send } from "@/lib/client";
import type { IssuedKey } from "@/lib/types";

export function NewTeamForm() {
  const router = useRouter();
  const [name, setName] = useState("");
  const [rpm, setRpm] = useState("");
  const [budget, setBudget] = useState("");
  const [issued, setIssued] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const outcome = await send<IssuedKey>("POST", "/bff/cp/teams", {
      name,
      rpm_limit: rpm ? Number(rpm) : null,
      budget_inr: budget || null,
    });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setIssued(outcome.data.api_key);
    setName("");
    setRpm("");
    setBudget("");
    router.refresh();
  }

  if (issued) {
    return <IssuedKeyPanel apiKey={issued} onDone={() => setIssued(null)} />;
  }
  return (
    <Stack>
      <FormRow onSubmit={submit}>
        <Field label="Name" className="min-w-52 flex-2">
          <Input
            required
            maxLength={200}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Food Delivery"
          />
        </Field>
        <Field label="Key limit (requests/min)" className="min-w-40 flex-1">
          <Input
            type="number"
            min={1}
            max={1000000}
            value={rpm}
            onChange={(e) => setRpm(e.target.value)}
            placeholder="none"
          />
        </Field>
        <Field label="Monthly budget (₹)" className="min-w-40 flex-1">
          <Input
            inputMode="decimal"
            pattern="\d{1,9}(\.\d{1,6})?"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            placeholder="none"
          />
        </Field>
        <Button type="submit" busy={busy} icon={Plus}>
          Create team
        </Button>
      </FormRow>
      {error && <Notice tone="error">{error}</Notice>}
    </Stack>
  );
}
