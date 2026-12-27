"use client";

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Button,
  Card,
  Columns,
  ConfirmButton,
  Field,
  FormMessage,
  Input,
  Mono,
  Section,
  Textarea,
  type Message,
} from "@/components/ui";
import { send } from "@/lib/client";
import type { RoutePolicy } from "@/lib/types";

const NEW_ROUTE: RoutePolicy = {
  strategy: "cheapest",
  candidates: [],
  strict_model: false,
  max_attempts: 4,
  per_attempt_timeout_ms: 60000,
  ttft_timeout_ms: 15000,
  total_deadline_ms: 120000,
  max_output_tokens: null,
  cache: { enabled: true, ttl_s: 3600, allow_high_temperature: false },
  guardrails: { pii_mode: "redact", schema_repair: true },
  shadow: null,
};

function RouteCard({
  teamId,
  name,
  policy,
  isNew,
  onCancel,
}: {
  teamId: string;
  name: string;
  policy: RoutePolicy;
  isNew?: boolean;
  onCancel?: () => void;
}) {
  const router = useRouter();
  const [routeName, setRouteName] = useState(name);
  const [draft, setDraft] = useState(JSON.stringify(policy, null, 2));
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);

  async function save() {
    let body: unknown;
    try {
      body = JSON.parse(draft);
    } catch {
      setMessage({ tone: "error", text: "This is not valid JSON." });
      return;
    }
    setBusy(true);
    const outcome = await send(
      "PUT",
      `/bff/cp/teams/${teamId}/routes/${encodeURIComponent(routeName)}`,
      body,
    );
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    setMessage({ tone: "info", text: "Saved and published." });
    if (isNew) {
      onCancel?.();
    }
    router.refresh();
  }

  async function remove() {
    const outcome = await send(
      "DELETE",
      `/bff/cp/teams/${teamId}/routes/${encodeURIComponent(name)}`,
    );
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    router.refresh();
  }

  return (
    <Card
      headingLevel="h3"
      title={isNew ? "New route" : name}
      actions={<Mono>X-Tomato-Route: {routeName || "…"}</Mono>}
    >
      <div className="space-y-3">
        {isNew && (
          <Field label="Route name">
            <Input
              value={routeName}
              onChange={(e) => setRouteName(e.target.value)}
              placeholder="route-name"
            />
          </Field>
        )}
        <Textarea
          code
          aria-label={`Policy JSON for ${routeName}`}
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={14}
        />
        <FormMessage message={message} />
        <div className="flex gap-2">
          <Button onClick={save} busy={busy} disabled={!routeName}>
            Save route
          </Button>
          {isNew && (
            <Button variant="secondary" onClick={onCancel}>
              Cancel
            </Button>
          )}
          {!isNew && name !== "default" && (
            <ConfirmButton
              label="Delete"
              title={`Delete route "${name}"?`}
              confirmLabel="Delete route"
              onConfirm={remove}
            >
              Requests naming it then get 400 (unknown route).
            </ConfirmButton>
          )}
        </div>
      </div>
    </Card>
  );
}

export function RoutesEditor({
  teamId,
  routes,
  deployments,
}: {
  teamId: string;
  routes: Record<string, RoutePolicy>;
  deployments: string[];
}) {
  const [adding, setAdding] = useState(false);
  return (
    <Section
      title="Routes"
      description={
        <>
          The server checks every field (strategy: cheapest · fastest · best_quality; timeouts
          within the deadline; known deployments). To compare a candidate on real traffic, set{" "}
          <Mono>{'"shadow": {"deployment": "…", "sample_rate": 0.1}'}</Mono> (results under Shadow
          traffic). Deployments: <Mono>{deployments.join(", ")}</Mono>
        </>
      }
      actions={
        !adding && (
          <Button variant="secondary" icon={Plus} onClick={() => setAdding(true)}>
            Add route
          </Button>
        )
      }
    >
      <Columns count={2}>
        {adding && (
          <RouteCard
            teamId={teamId}
            name=""
            policy={NEW_ROUTE}
            isNew
            onCancel={() => setAdding(false)}
          />
        )}
        {Object.entries(routes).map(([name, policy]) => (
          <RouteCard
            key={`${name}-${JSON.stringify(policy)}`}
            teamId={teamId}
            name={name}
            policy={policy}
          />
        ))}
      </Columns>
    </Section>
  );
}
