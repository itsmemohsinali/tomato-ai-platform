"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button, FormMessage, Muted, Stack, type Message } from "@/components/ui";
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
  const [message, setMessage] = useState<Message | null>(null);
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
      <Muted>The best variant&apos;s prompt version (v{version}) is already in production.</Muted>
    );
  }
  return (
    <Stack>
      <div className="flex flex-wrap items-center gap-3">
        <Button onClick={promote} busy={busy}>
          Promote v{version} to production
        </Button>
        <Muted>
          Best: {label}. production is {current === undefined ? "not set" : `v${current}`}. The
          model is chosen by the route, not the prompt.
        </Muted>
      </div>
      <FormMessage message={message} />
    </Stack>
  );
}
