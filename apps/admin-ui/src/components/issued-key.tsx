"use client";

import { Check, Copy } from "lucide-react";
import { useState } from "react";

import { Button, KeyChip, Notice } from "@/components/ui";

/** A new API key, shown once: it is not stored anywhere and cannot be shown again. */
export function IssuedKeyPanel({ apiKey, onDone }: { apiKey: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    await navigator.clipboard.writeText(apiKey);
    setCopied(true);
  }

  return (
    <Notice tone="success" role="alert">
      <p className="font-medium">
        Copy this API key now. It is shown only once and is not stored anywhere.
      </p>
      <div className="my-2">
        <KeyChip>{apiKey}</KeyChip>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" icon={copied ? Check : Copy} onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </Button>
        <Button variant="secondary" onClick={onDone}>
          I have saved it
        </Button>
      </div>
    </Notice>
  );
}
