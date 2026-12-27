"use client";

import { Send } from "lucide-react";
import { useState, type FormEvent } from "react";

import {
  Badge,
  Button,
  Card,
  Field,
  Input,
  Mono,
  Muted,
  Notice,
  Select,
  Stack,
  TextLink,
  Well,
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
    <Stack>
      <Card>
        <div className="flex flex-wrap items-end gap-3">
          <Field label="Demo customer" className="w-72">
            <Select value={customerId} onChange={(e) => setCustomerId(e.target.value)}>
              {customers.map((customer) => (
                <option key={customer.id} value={customer.id}>
                  {customer.name} · {customer.city} ({customer.id})
                </option>
              ))}
            </Select>
          </Field>
          <Button
            variant={sessionId ? "secondary" : "primary"}
            onClick={start}
            disabled={busy || !customerId}
          >
            {sessionId ? "Start a new conversation" : "Start conversation"}
          </Button>
          {sessionId && (
            <span className="text-ink-muted sm:pb-1.5">
              Session <Mono>{sessionId}</Mono> ·{" "}
              <TextLink href={`/sessions/${sessionId}`}>Session view</TextLink>
            </span>
          )}
        </div>
      </Card>
      {sessionId && (
        <Card title="Conversation">
          <Stack>
            {entries.length === 0 && !busy && (
              <Muted>Write as the customer, or pick an example below.</Muted>
            )}
            <ol aria-live="polite" className="space-y-3 empty:hidden">
              {entries.map((entry, index) =>
                entry.role === "customer" ? (
                  <li
                    key={index}
                    className="ml-auto w-fit max-w-xl rounded-md bg-brand-soft px-3 py-2 break-words"
                  >
                    {entry.text}
                  </li>
                ) : (
                  <li key={index} className="max-w-2xl">
                    <AgentReply turn={entry.turn} />
                  </li>
                ),
              )}
              {busy && <li className="text-ink-muted">The agent is thinking…</li>}
            </ol>
            {error && <Notice tone="error">{error}</Notice>}
            <form onSubmit={submit} className="flex gap-2">
              <Input
                aria-label="Message"
                value={text}
                maxLength={2000}
                onChange={(e) => setText(e.target.value)}
                placeholder="Write as the customer…"
              />
              <Button type="submit" icon={Send} disabled={busy || !text.trim()}>
                Send
              </Button>
            </form>
            <div className="flex flex-wrap gap-2">
              {EXAMPLES.map((example) => (
                <Button key={example} variant="secondary" onClick={() => setText(example)}>
                  {example}
                </Button>
              ))}
            </div>
          </Stack>
        </Card>
      )}
      {!sessionId && error && <Notice tone="error">{error}</Notice>}
    </Stack>
  );
}

function AgentReply({ turn }: { turn: AgentTurn }) {
  return (
    <Well>
      <p className="break-words whitespace-pre-wrap">{turn.reply}</p>
      {turn.escalated && (
        <div className="mt-2">
          <Badge tone="warning">escalated to a person</Badge>
        </div>
      )}
      {turn.steps.length > 0 && (
        <details className="mt-2">
          <summary className="cursor-pointer text-xs text-ink-muted">
            {turn.steps.length} tool call{turn.steps.length === 1 ? "" : "s"}
          </summary>
          <ul className="mt-2 space-y-1">
            {turn.steps.map((step, index) => (
              <li key={index} className="rounded-sm bg-surface p-2 font-mono text-xs break-words">
                {step.tool}({JSON.stringify(step.arguments)}) → {JSON.stringify(step.result)}
              </li>
            ))}
          </ul>
        </details>
      )}
      <div className="mt-2 flex flex-wrap gap-3 text-xs">
        {turn.trace_ids.map((traceId, index) => (
          <TextLink key={traceId} href={`/traces/${traceId}`}>
            View trace {index + 1}
          </TextLink>
        ))}
      </div>
    </Well>
  );
}
