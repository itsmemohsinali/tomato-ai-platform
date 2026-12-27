"use client";

import { Plus } from "lucide-react";
import { useState } from "react";

import { Button, Columns, Mono, Section } from "@/components/ui";
import type { Deployment, RoutePolicy } from "@/lib/types";

import { RouteForm } from "./route-form";

const NEW_ROUTE: RoutePolicy = {
  strategy: "cheapest",
  candidates: [],
  strict_model: false,
  max_attempts: 4,
  per_attempt_timeout_ms: 60000,
  ttft_timeout_ms: 15000,
  total_deadline_ms: 120000,
  max_output_tokens: null,
  cache: {
    enabled: true,
    ttl_s: 3600,
    allow_high_temperature: false,
    semantic: true,
    threshold: 0.92,
  },
  guardrails: { pii_mode: "redact", schema_repair: true },
  shadow: null,
};

export function RoutesEditor({
  teamId,
  routes,
  deployments,
}: {
  teamId: string;
  routes: Record<string, RoutePolicy>;
  deployments: Deployment[];
}) {
  const [adding, setAdding] = useState(false);
  return (
    <Section
      title="Routes"
      description={
        <>
          One route per use, such as chat or refunds. An app picks one with the header{" "}
          <Mono>X-Tomato-Route</Mono>; without it, <Mono>default</Mono> is used.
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
          <RouteForm
            teamId={teamId}
            name=""
            policy={NEW_ROUTE}
            deployments={deployments}
            onClose={() => setAdding(false)}
          />
        )}
        {Object.entries(routes).map(([name, policy]) => (
          <RouteForm
            key={name}
            teamId={teamId}
            name={name}
            policy={policy}
            deployments={deployments}
          />
        ))}
      </Columns>
    </Section>
  );
}
