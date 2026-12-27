import { ChevronRight } from "lucide-react";
import type { ReactNode } from "react";

/** Settings most people never change, folded away; `summary` says what they are set to now. */
export function Disclosure({
  label,
  summary,
  children,
}: {
  label: string;
  summary: string;
  children: ReactNode;
}) {
  return (
    <details className="group">
      <summary className="flex min-h-8 cursor-pointer list-none items-center gap-1 text-sm text-ink-muted hover:text-ink max-md:min-h-11">
        <ChevronRight
          aria-hidden
          className="size-4 shrink-0 transition-transform duration-150 group-open:rotate-90"
          strokeWidth={1.5}
        />
        <span className="min-w-0">
          <span className="font-medium">{label}</span>
          <span className="block text-xs break-words group-open:hidden">{summary}</span>
        </span>
      </summary>
      <div className="mt-2">{children}</div>
    </details>
  );
}
