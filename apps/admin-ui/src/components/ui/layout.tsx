import type { FormHTMLAttributes, ReactNode } from "react";

export function PageHeader({
  title,
  description,
  actions,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="mb-4 flex flex-wrap items-end justify-between gap-3">
      <div className="min-w-0">
        <h1 className="text-title font-medium break-words">{title}</h1>
        {description && (
          <p className="max-w-3xl text-sm break-words text-ink-muted">{description}</p>
        )}
      </div>
      {actions}
    </header>
  );
}

/** Blocks under each other with the standard gap between cards. */
export function Stack({ children }: { children: ReactNode }) {
  return <div className="grid grid-cols-1 gap-3">{children}</div>;
}

const COLUMNS = {
  2: "lg:grid-cols-2",
  3: "sm:grid-cols-2 lg:grid-cols-3",
  4: "sm:grid-cols-2 lg:grid-cols-4",
};

/** Equal columns that become one column on a phone. */
export function Columns({ count, children }: { count: keyof typeof COLUMNS; children: ReactNode }) {
  return <div className={`grid grid-cols-1 gap-3 ${COLUMNS[count]}`}>{children}</div>;
}

/** A titled group of cards. */
export function Section({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description?: ReactNode;
  actions?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section aria-label={title} className="mt-2">
      <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-base font-medium">{title}</h2>
          {description && (
            <p className="max-w-3xl text-sm break-words text-ink-muted">{description}</p>
          )}
        </div>
        {actions}
      </div>
      {children}
    </section>
  );
}

/** A form whose fields and buttons sit on one line where there is room. */
export function FormRow({ children, ...rest }: FormHTMLAttributes<HTMLFormElement>) {
  return (
    <form className="flex flex-wrap items-end gap-3" {...rest}>
      {children}
    </form>
  );
}
