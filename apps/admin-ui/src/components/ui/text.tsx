import Link from "next/link";
import type { ReactNode } from "react";

export function TextLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="font-medium text-action hover:underline">
      {children}
    </Link>
  );
}

export function Mono({ children }: { children: ReactNode }) {
  return <span className="font-mono text-xs wrap-anywhere">{children}</span>;
}

/** A paragraph of supporting text. */
export function Muted({ children }: { children: ReactNode }) {
  return <p className="text-sm break-words text-ink-muted">{children}</p>;
}

/** A quiet grey box for content inside a card, where a second card would be too much. */
export function Well({ label, children }: { label?: ReactNode; children: ReactNode }) {
  return (
    <div className="min-w-0 rounded-sm bg-muted p-2.5">
      {label && <div className="mb-1 text-xs font-medium text-ink-muted">{label}</div>}
      {children}
    </div>
  );
}

export function CodeBlock({ children }: { children: ReactNode }) {
  return <pre className="overflow-auto font-mono text-xs whitespace-pre-wrap">{children}</pre>;
}

/** Name and value pairs. */
export function DetailList({ children }: { children: ReactNode }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fit,minmax(min(11rem,100%),1fr))] gap-3">
      {children}
    </dl>
  );
}

export function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-ink-muted">{label}</dt>
      <dd className="mt-0.5 text-sm break-words">{children}</dd>
    </div>
  );
}
