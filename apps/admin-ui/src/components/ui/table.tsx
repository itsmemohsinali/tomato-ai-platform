import type { ReactNode } from "react";

import { ButtonLink } from "./button";

/** A column heading; numbers are right-aligned, so their heading is too. */
export type Column = string | { label: string; numeric: true };

/** Fills its card edge to edge. `empty` is the line shown instead of rows. */
export function Table({
  head,
  children,
  empty,
}: {
  head: Column[];
  children: ReactNode;
  empty?: ReactNode;
}) {
  return (
    <div className="relative -mx-4 overflow-x-auto border-t border-line last:-mb-4 last:rounded-b-md">
      <table className="w-full text-left text-sm">
        <thead className="bg-muted text-control text-ink-muted">
          <tr>
            {head.map((column, index) => {
              const { label, numeric } =
                typeof column === "string" ? { label: column, numeric: false } : column;
              return (
                <th
                  key={index}
                  scope="col"
                  className={`h-10 px-3 font-normal whitespace-nowrap first:pl-4 last:pr-4 ${
                    numeric ? "text-right" : ""
                  }`}
                >
                  {label || <span className="sr-only">Actions</span>}
                </th>
              );
            })}
          </tr>
        </thead>
        <tbody className="divide-y divide-line border-t border-line *:hover:bg-canvas">
          {children}
        </tbody>
      </table>
      {empty && <p className="px-4 py-5 text-center text-sm text-ink-muted">{empty}</p>}
    </div>
  );
}

const LOOKS = {
  plain: "",
  strong: "font-medium",
  muted: "text-ink-muted",
  mono: "font-mono text-xs",
};

export function Td({
  children,
  look = "plain",
  numeric = false,
  wrap = false,
  title,
  className = "",
}: {
  children: ReactNode;
  look?: keyof typeof LOOKS;
  numeric?: boolean;
  wrap?: boolean;
  title?: string;
  className?: string;
}) {
  return (
    <td
      title={title}
      className={`h-11 px-3 py-1.5 first:pl-4 last:pr-4 ${LOOKS[look]} ${
        numeric ? "text-right tabular-nums" : ""
      } ${wrap ? "min-w-60 break-words whitespace-pre-wrap" : "whitespace-nowrap"} ${className}`}
    >
      {children}
    </td>
  );
}

type PageLink = { href: string; label: string };

/** Under a list: how much is shown, a link back to the start, and one to the next page. */
export function Pager({
  shown,
  first,
  next,
}: {
  shown: number;
  first?: PageLink;
  next?: PageLink;
}) {
  return (
    <nav aria-label="Pages" className="mt-3 flex min-h-8 items-center justify-between gap-2">
      <span className="text-xs text-ink-muted">
        {shown} on this page{next ? "" : " · end of list"}
      </span>
      <span className="flex gap-2">
        {first && <ButtonLink href={first.href}>{first.label}</ButtonLink>}
        {next && <ButtonLink href={next.href}>{next.label}</ButtonLink>}
      </span>
    </nav>
  );
}
