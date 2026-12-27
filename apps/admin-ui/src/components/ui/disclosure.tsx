import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

/** Settings most people never need, folded away under one line. */
export function Disclosure({ label, children }: { label: string; children: ReactNode }) {
  return (
    <details className="group">
      <summary className="flex min-h-8 cursor-pointer list-none items-center gap-1 text-sm font-medium text-ink-muted hover:text-ink max-md:min-h-11">
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 transition-transform duration-150 group-open:rotate-90"
          strokeWidth={1.5}
        />
        {label}
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}
