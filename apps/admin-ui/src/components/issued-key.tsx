"use client";

import { useState } from "react";

import { secondaryButtonClass } from "@/components/ui";

/** A new API key, shown once: it is not stored anywhere and cannot be shown again. */
export function IssuedKeyPanel({ apiKey, onDone }: { apiKey: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    await navigator.clipboard.writeText(apiKey);
    setCopied(true);
  }

  return (
    <div role="alert" className="space-y-2 rounded-md border border-emerald-300 bg-emerald-50 p-4">
      <p className="text-sm font-medium text-emerald-900">
        Copy this API key now. It is shown only once and is not stored anywhere.
      </p>
      <code className="block break-all rounded bg-white p-2 font-mono text-xs">{apiKey}</code>
      <div className="flex gap-2">
        <button type="button" onClick={copy} className={secondaryButtonClass}>
          {copied ? "Copied" : "Copy"}
        </button>
        <button type="button" onClick={onDone} className={secondaryButtonClass}>
          I have saved it
        </button>
      </div>
    </div>
  );
}
