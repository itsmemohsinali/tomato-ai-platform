"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Notice, buttonClass } from "@/components/ui";
import { send } from "@/lib/client";

export function PromoteWinner({
  promptId,
  version,
  current,
  label,
}: {
  promptId: string;
  version: number;
  current: number | undefined;
  label: string;
}) {
  const router = useRouter();
  const [message, setMessage] = useState<{ tone: "info" | "error"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function promote() {
    setBusy(true);
    const outcome = await send("PUT", `/bff/cp/prompts/${promptId}/labels/production`, { version });
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    setMessage({ tone: "info", text: `production now serves v${version}.` });
    router.refresh();
  }

  if (current === version) {
    return (
      <p className="text-sm text-stone-600">
        The best variant&apos;s prompt version (v{version}) is already in production.
      </p>
    );
  }
  return (
    <div className="flex flex-wrap items-center gap-3">
      <button type="button" onClick={promote} disabled={busy} className={buttonClass}>
        Promote v{version} to production
      </button>
      <span className="text-sm text-stone-500">
        Best: {label}. production is {current === undefined ? "not set" : `v${current}`}. The model
        is chosen by the route, not the prompt.
      </span>
      {message && <Notice tone={message.tone}>{message.text}</Notice>}
    </div>
  );
}
