"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  Button,
  Checkbox,
  Columns,
  Field,
  FormMessage,
  Input,
  type Message,
} from "@/components/ui";
import { send } from "@/lib/client";
import { formatInr, rupeesToMicro } from "@/lib/format";
import type { BudgetPolicy } from "@/lib/types";

function rupees(micro: number | null | undefined): string {
  return micro == null ? "" : formatInr(micro).replace(/[₹,]/g, "");
}

export function BudgetForm({ teamId, budget }: { teamId: string; budget: BudgetPolicy | null }) {
  const router = useRouter();
  const [inr, setInr] = useState(rupees(budget?.limit_micro_inr));
  const [tokens, setTokens] = useState(budget?.limit_tokens?.toString() ?? "");
  const [strict, setStrict] = useState(budget?.strict ?? false);
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(event: FormEvent) {
    event.preventDefault();
    const micro = inr ? rupeesToMicro(inr) : null;
    if (inr && micro === null) {
      setMessage({ tone: "error", text: "Enter rupees with at most 6 decimals." });
      return;
    }
    setBusy(true);
    const outcome = await send("PUT", `/bff/cp/teams/${teamId}/budget`, {
      limit_micro_inr: micro,
      limit_tokens: tokens ? Number(tokens) : null,
      strict,
    });
    setBusy(false);
    setMessage(
      outcome.ok
        ? { tone: "info", text: "Budget saved." }
        : { tone: "error", text: outcome.message },
    );
    router.refresh();
  }

  async function clear() {
    setBusy(true);
    const outcome = await send("DELETE", `/bff/cp/teams/${teamId}/budget`);
    setBusy(false);
    if (outcome.ok) {
      setInr("");
      setTokens("");
      setStrict(false);
    }
    setMessage(
      outcome.ok
        ? { tone: "info", text: "Budget removed; spend is still counted." }
        : { tone: "error", text: outcome.message },
    );
    router.refresh();
  }

  return (
    <form onSubmit={save} className="space-y-3">
      <Columns count={2}>
        <Field label="Rupees per month (₹)">
          <Input
            inputMode="decimal"
            value={inr}
            onChange={(e) => setInr(e.target.value)}
            placeholder="no limit"
          />
        </Field>
        <Field label="Tokens per month">
          <Input
            type="number"
            min={0}
            value={tokens}
            onChange={(e) => setTokens(e.target.value)}
            placeholder="no limit"
          />
        </Field>
      </Columns>
      <Checkbox checked={strict} onChange={(e) => setStrict(e.target.checked)}>
        Never go over: also refuse a request that might not fit in what is left
      </Checkbox>
      <FormMessage message={message} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" busy={busy} disabled={!inr && !tokens}>
          Save budget
        </Button>
        {budget && (
          <Button variant="secondary" onClick={clear} disabled={busy}>
            Remove budget
          </Button>
        )}
      </div>
    </form>
  );
}
