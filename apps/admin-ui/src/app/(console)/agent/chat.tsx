"use client";

import { useState, type FormEvent } from "react";

import {
  Badge,
  Card,
  Notice,
  TextLink,
  buttonClass,
  inputClass,
  secondaryButtonClass,
} from "@/components/ui";
import { send } from "@/lib/client";
import type { AgentTurn, Customer } from "@/lib/types";

type Entry = { role: "customer"; text: string } | { role: "agent"; turn: AgentTurn };

const EXAMPLES = [
  "My order TMT-2001 arrived very late, I want a refund",
  "Order TMT-2003 was cold, refund ₹2440 please",
  "TMT-2002 was missing the raita",
];

export function Chat({ customers }: { customers: Customer[] }) {
  const [customerId, setCustomerId] = useState(customers[0]?.id ?? "");
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [text, setText] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true);
    setError(null);
    const outcome = await send<{ session_id: string }>("POST", "/bff/agent/sessions", {
      customer_id: customerId,
    });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setSessionId(outcome.data.session_id);
    setEntries([]);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!sessionId || !text.trim()) {
      return;
    }
    const message = text.trim();
    setEntries((current) => [...current, { role: "customer", text: message }]);
    setText("");
    setBusy(true);
    setError(null);
    const outcome = await send<AgentTurn>("POST", `/bff/agent/sessions/${sessionId}/messages`, {
      text: message,
    });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setEntries((current) => [...current, { role: "agent", turn: outcome.data }]);
  }

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-sm">
            <span className="mb-1 block text-stone-500">Demo customer</span>
            <select
              value={customerId}
              onChange={(e) => setCustomerId(e.target.value)}
              className={`${inputClass} w-72`}
            >
              {customers.map((customer) => (
                <option key={customer.id} value={customer.id}>
                  {customer.name} · {customer.city} ({customer.id})
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            onClick={start}
            disabled={busy || !customerId}
            className={sessionId ? secondaryButtonClass : buttonClass}
          >
            {sessionId ? "Start a new conversation" : "Start conversation"}
          </button>
          {sessionId && (
            <span className="text-sm text-stone-500">
              Session <span className="font-mono text-xs">{sessionId}</span> ·{" "}
              <TextLink href={`/sessions/${sessionId}`}>Session view</TextLink>
            </span>
          )}
        </div>
      </Card>
      {sessionId && (
        <Card>
          <ol aria-live="polite" className="mb-4 space-y-3">
            {entries.map((entry, index) =>
              entry.role === "customer" ? (
                <li
                  key={index}
                  className="ml-auto max-w-xl rounded-lg bg-tomato-600 px-4 py-2 text-sm text-white"
                >
                  {entry.text}
                </li>
              ) : (
                <li
                  key={index}
                  className="max-w-2xl rounded-lg border border-stone-200 bg-stone-50 px-4 py-3 text-sm"
                >
                  <p className="whitespace-pre-wrap">{entry.turn.reply}</p>
                  {entry.turn.escalated && (
                    <div className="mt-2">
                      <Badge tone="warn">escalated to a person</Badge>
                    </div>
                  )}
                  {entry.turn.steps.length > 0 && (
                    <details className="mt-2">
                      <summary className="cursor-pointer text-xs text-stone-500">
                        {entry.turn.steps.length} tool call
                        {entry.turn.steps.length === 1 ? "" : "s"}
                      </summary>
                      <ul className="mt-2 space-y-1">
                        {entry.turn.steps.map((step, stepIndex) => (
                          <li key={stepIndex} className="rounded bg-white p-2 font-mono text-xs">
                            {step.tool}({JSON.stringify(step.arguments)}) →{" "}
                            {JSON.stringify(step.result)}
                          </li>
                        ))}
                      </ul>
                    </details>
                  )}
                  <div className="mt-2 flex flex-wrap gap-3 text-xs">
                    {entry.turn.trace_ids.map((traceId, traceIndex) => (
                      <TextLink key={traceId} href={`/traces/${traceId}`}>
                        View trace {traceIndex + 1}
                      </TextLink>
                    ))}
                  </div>
                </li>
              ),
            )}
            {busy && <li className="text-sm text-stone-500">The agent is thinking…</li>}
          </ol>
          {error && (
            <div className="mb-3">
              <Notice tone="error">{error}</Notice>
            </div>
          )}
          <form onSubmit={submit} className="flex gap-2">
            <label htmlFor="message" className="sr-only">
              Message
            </label>
            <input
              id="message"
              value={text}
              maxLength={2000}
              onChange={(e) => setText(e.target.value)}
              placeholder="Write as the customer…"
              className={inputClass}
            />
            <button type="submit" disabled={busy || !text.trim()} className={buttonClass}>
              Send
            </button>
          </form>
          <div className="mt-2 flex flex-wrap gap-2">
            {EXAMPLES.map((example) => (
              <button
                key={example}
                type="button"
                onClick={() => setText(example)}
                className="rounded-full border border-stone-200 px-3 py-1 text-xs text-stone-600 hover:bg-stone-50"
              >
                {example}
              </button>
            ))}
          </div>
        </Card>
      )}
      {!sessionId && error && <Notice tone="error">{error}</Notice>}
    </div>
  );
}
