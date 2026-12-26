"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass, secondaryButtonClass } from "@/components/ui";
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
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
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
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Rupee limit (₹ per month)</span>
          <input
            inputMode="decimal"
            value={inr}
            onChange={(e) => setInr(e.target.value)}
            className={inputClass}
            placeholder="none"
          />
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Token limit (per month)</span>
          <input
            type="number"
            min={0}
            value={tokens}
            onChange={(e) => setTokens(e.target.value)}
            className={inputClass}
            placeholder="none"
          />
        </label>
      </div>
      <label className="flex items-start gap-2 text-sm">
        <input
          type="checkbox"
          checked={strict}
          onChange={(e) => setStrict(e.target.checked)}
          className="mt-1"
        />
        <span>
          Strict: refuse a request unless its full estimated cost still fits. Off: allow while any
          budget is left (a small overshoot is possible).
        </span>
      </label>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
      <div className="flex gap-2">
        <button type="submit" disabled={busy || (!inr && !tokens)} className={buttonClass}>
          Save budget
        </button>
        {budget && (
          <button type="button" onClick={clear} disabled={busy} className={secondaryButtonClass}>
            Remove budget
          </button>
        )}
      </div>
    </form>
  );
}
