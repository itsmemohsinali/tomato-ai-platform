"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  Notice,
  buttonClass,
  dangerButtonClass,
  inputClass,
  secondaryButtonClass,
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
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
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
    if (
      !window.confirm(`Delete route "${name}"? Requests naming it then get 400 (unknown route).`)
    ) {
      return;
    }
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
    <div className="rounded-md border border-stone-200 p-4">
      <div className="mb-3 flex items-center gap-3">
        {isNew ? (
          <label className="text-sm">
            <span className="sr-only">Route name</span>
            <input
              value={routeName}
              onChange={(e) => setRouteName(e.target.value)}
              placeholder="route-name"
              className={`${inputClass} w-56`}
            />
          </label>
        ) : (
          <h3 className="font-mono text-sm font-semibold">{name}</h3>
        )}
        <span className="text-xs text-stone-500">X-Tomato-Route: {routeName || "…"}</span>
      </div>
      <label className="sr-only" htmlFor={`route-${name || "new"}`}>
        Policy JSON for {routeName}
      </label>
      <textarea
        id={`route-${name || "new"}`}
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        rows={14}
        spellCheck={false}
        className={`${inputClass} font-mono text-xs`}
      />
      {message && (
        <div className="mt-3">
          <Notice tone={message.tone}>{message.text}</Notice>
        </div>
      )}
      <div className="mt-3 flex gap-2">
        <button type="button" onClick={save} disabled={busy || !routeName} className={buttonClass}>
          Save route
        </button>
        {isNew && (
          <button type="button" onClick={onCancel} className={secondaryButtonClass}>
            Cancel
          </button>
        )}
        {!isNew && name !== "default" && (
          <button type="button" onClick={remove} className={dangerButtonClass}>
            Delete
          </button>
        )}
      </div>
    </div>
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
    <div className="space-y-4">
      <p className="text-sm text-stone-500">
        The server checks every field (strategy: cheapest · fastest · best_quality; timeouts within
        the deadline; known deployments). To compare a candidate on real traffic, set{" "}
        <span className="font-mono text-xs">
          {'"shadow": {"deployment": "…", "sample_rate": 0.1}'}
        </span>{" "}
        (results under Shadow traffic). Deployments:{" "}
        <span className="font-mono text-xs">{deployments.join(", ")}</span>
      </p>
      <div className="grid gap-4 xl:grid-cols-2">
        {Object.entries(routes).map(([name, policy]) => (
          <RouteCard
            key={`${name}-${JSON.stringify(policy)}`}
            teamId={teamId}
            name={name}
            policy={policy}
          />
        ))}
        {adding && (
          <RouteCard
            teamId={teamId}
            name=""
            policy={NEW_ROUTE}
            isNew
            onCancel={() => setAdding(false)}
          />
        )}
      </div>
      {!adding && (
        <button type="button" onClick={() => setAdding(true)} className={secondaryButtonClass}>
          Add route
        </button>
      )}
    </div>
  );
}
