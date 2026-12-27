import { ChevronLeft, ChevronRight } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import { formatCount } from "@/lib/format";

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
        <tbody className="divide-y divide-line border-t border-line *:relative *:hover:bg-canvas">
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

/** Goes inside one cell of a row and makes the whole row open the page behind it. */
export function RowLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="font-medium text-action after:absolute after:inset-0">
      {children}
    </Link>
  );
}

const PAGE_BOX =
  "inline-flex h-8 min-w-8 items-center justify-center gap-1 rounded-sm border px-2 text-control font-medium tabular-nums transition-colors duration-150 max-md:h-11 max-md:min-w-9";

/** First, last, current and its neighbours; `null` stands for the pages left out between. */
function pageNumbers(current: number, last: number): (number | null)[] {
  const shown = [1, current - 1, current, current + 1, last].filter(
    (page, index, all) => page >= 1 && page <= last && all.indexOf(page) === index,
  );
  shown.sort((a, b) => a - b);
  return shown.flatMap((page, index) => {
    const gap = index === 0 ? 0 : page - shown[index - 1];
    return gap > 2 ? [null, page] : gap === 2 ? [page - 1, page] : [page];
  });
}

function PageStep({ href, label }: { href: string | null; label: "Previous" | "Next" }) {
  const Icon = label === "Previous" ? ChevronLeft : ChevronRight;
  const icon = <Icon aria-hidden className="size-4 shrink-0" strokeWidth={1.5} />;
  const content = (
    <>
      {label === "Previous" && icon}
      <span className="max-md:sr-only">{label}</span>
      {label === "Next" && icon}
    </>
  );
  return href ? (
    <Link href={href} className={`${PAGE_BOX} border-line-strong bg-surface hover:bg-hover`}>
      {content}
    </Link>
  ) : (
    <span aria-disabled className={`${PAGE_BOX} border-line text-ink-muted opacity-50`}>
      {content}
    </span>
  );
}

/** Under a list: which rows are shown, and numbered links to every page. */
export function Pager({
  page,
  size,
  total,
  href,
}: {
  page: number;
  size: number;
  total: number;
  href: (page: number) => string;
}) {
  const last = Math.max(1, Math.ceil(total / size));
  const from = (page - 1) * size + 1;
  return (
    <nav aria-label="Pages" className="mt-3 flex flex-wrap items-center justify-between gap-2">
      <span className="text-xs text-ink-muted">
        {from <= total
          ? `${formatCount(from)}–${formatCount(Math.min(total, page * size))} of ${formatCount(total)}`
          : `${formatCount(total)} in total`}
      </span>
      <span className="flex flex-wrap items-center gap-1">
        <PageStep label="Previous" href={page > 1 ? href(Math.min(page - 1, last)) : null} />
        {pageNumbers(Math.min(page, last), last).map((number, index) =>
          number === null ? (
            <span key={`gap-${index}`} aria-hidden className="px-1 text-ink-muted">
              …
            </span>
          ) : (
            <Link
              key={number}
              href={href(number)}
              aria-label={`Page ${number}`}
              aria-current={number === page ? "page" : undefined}
              className={`${PAGE_BOX} ${
                number === page
                  ? "border-transparent bg-action text-on-action"
                  : "border-line-strong bg-surface hover:bg-hover"
              }`}
            >
              {number}
            </Link>
          ),
        )}
        <PageStep label="Next" href={page < last ? href(page + 1) : null} />
      </span>
    </nav>
  );
}
