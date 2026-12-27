import { ChevronDown } from "lucide-react";
import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";

const CONTROL =
  "w-full rounded-sm border border-line-strong bg-surface px-2.5 text-sm text-ink transition-colors duration-150 placeholder:text-ink-muted focus:border-brand focus:ring-1 focus:ring-brand focus:outline-none disabled:opacity-50";
const SINGLE_LINE = "h-8 max-md:h-11";

/** A labelled control; the label is the accessible name, `hint` is extra help below. */
export function Field({
  label,
  hint,
  className = "",
  children,
}: {
  label: string;
  hint?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={`min-w-0 ${className}`}>
      <label className="block">
        <span className="mb-1 block text-xs font-medium">{label}</span>
        {children}
      </label>
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
    </div>
  );
}

export function Input({ className = "", ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={`${CONTROL} ${SINGLE_LINE} ${className}`} {...rest} />;
}

export function Select({ children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return (
    <span className="relative block">
      <select className={`${CONTROL} ${SINGLE_LINE} appearance-none truncate pr-8`} {...rest}>
        {children}
      </select>
      <ChevronDown
        aria-hidden
        className="pointer-events-none absolute top-1/2 right-2 size-4 -translate-y-1/2 text-ink-muted"
        strokeWidth={1.5}
      />
    </span>
  );
}

export function Textarea({
  code = false,
  ...rest
}: { code?: boolean } & TextareaHTMLAttributes<HTMLTextAreaElement>) {
  return (
    <textarea
      spellCheck={code ? false : undefined}
      className={`${CONTROL} block py-2 ${code ? "font-mono text-xs" : ""}`}
      {...rest}
    />
  );
}

export function FileInput(props: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      type="file"
      className="block w-full text-sm text-ink-muted file:mr-2 file:h-8 file:cursor-pointer file:rounded-sm file:border file:border-solid file:border-line-strong file:bg-muted file:px-3 file:text-control file:font-medium file:text-ink hover:file:bg-hover max-md:file:h-11"
      {...props}
    />
  );
}

export function Checkbox({
  children,
  ...rest
}: { children: ReactNode } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className="flex items-start gap-2 text-sm max-md:py-2">
      <input type="checkbox" className="mt-0.5 size-4 shrink-0 accent-action" {...rest} />
      <span className="min-w-0 break-words">{children}</span>
    </label>
  );
}
