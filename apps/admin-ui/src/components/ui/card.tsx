import type { ReactNode } from "react";

export function Card({
  title,
  actions,
  headingLevel: Heading = "h2",
  children,
}: {
  title?: ReactNode;
  actions?: ReactNode;
  headingLevel?: "h2" | "h3";
  children: ReactNode;
}) {
  return (
    <section className="rounded-md border border-line bg-surface p-4 shadow-card">
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-2">
          {title && <Heading className="text-base font-medium break-words">{title}</Heading>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}
