import { KeyRound } from "lucide-react";
import type { ReactNode } from "react";

/** An API key, or the part of it that may be shown, set apart from the text around it. */
export function KeyChip({ children }: { children: ReactNode }) {
  return (
    <code className="inline-flex max-w-full items-center gap-2 rounded-sm border border-line-strong bg-muted px-2 py-1 font-mono text-xs text-ink">
      <KeyRound aria-hidden className="size-3.5 shrink-0 text-brand" strokeWidth={1.5} />
      <span className="break-all">{children}</span>
    </code>
  );
}
