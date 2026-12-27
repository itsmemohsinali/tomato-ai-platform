"use client";

import { useState } from "react";

import { Button, Notice } from "@/components/ui";
import { send } from "@/lib/client";
import type { ProviderCheck } from "@/lib/types";

/** Makes one free call to the provider with the saved key and shows what came back. */
export function ProviderCheckButton({ name }: { name: string }) {
  const [result, setResult] = useState<ProviderCheck | null>(null);
  const [busy, setBusy] = useState(false);

  async function check() {
    setBusy(true);
    const outcome = await send<ProviderCheck>("POST", `/bff/cp/providers/${name}/check`);
    setBusy(false);
    setResult(outcome.ok ? outcome.data : { is_live: false, detail: outcome.message });
  }

  return (
    <div className="space-y-2">
      <Button variant="secondary" onClick={check} busy={busy}>
        Test connection
      </Button>
      {result && <Notice tone={result.is_live ? "success" : "error"}>{result.detail}</Notice>}
    </div>
  );
}
