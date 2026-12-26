"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IssuedKeyPanel } from "@/components/issued-key";
import { Notice, buttonClass, inputClass } from "@/components/ui";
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
    <form onSubmit={submit} className="grid gap-3 md:grid-cols-[2fr_1fr_1fr_auto] md:items-end">
      <label className="text-sm">
        <span className="mb-1 block text-stone-500">Name</span>
        <input
          required
          maxLength={200}
          value={name}
          onChange={(e) => setName(e.target.value)}
          className={inputClass}
          placeholder="Food Delivery"
        />
      </label>
      <label className="text-sm">
        <span className="mb-1 block text-stone-500">Key limit (requests/min)</span>
        <input
          type="number"
          min={1}
          max={1000000}
          value={rpm}
          onChange={(e) => setRpm(e.target.value)}
          className={inputClass}
          placeholder="none"
        />
      </label>
      <label className="text-sm">
        <span className="mb-1 block text-stone-500">Monthly budget (₹)</span>
        <input
          inputMode="decimal"
          pattern="\d{1,9}(\.\d{1,6})?"
          value={budget}
          onChange={(e) => setBudget(e.target.value)}
          className={inputClass}
          placeholder="none"
        />
      </label>
      <button type="submit" disabled={busy} className={buttonClass}>
        Create team
      </button>
      {error && (
        <div className="md:col-span-4">
          <Notice tone="error">{error}</Notice>
        </div>
      )}
    </form>
  );
}
