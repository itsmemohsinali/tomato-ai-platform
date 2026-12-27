import { LoaderCircle, type LucideIcon } from "lucide-react";
import Link from "next/link";
import type { ButtonHTMLAttributes, ReactNode } from "react";

const BASE =
  "relative inline-flex items-center justify-center gap-2 rounded-sm border text-control font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50";

const VARIANTS = {
  primary: "border-transparent bg-action text-on-action enabled:hover:bg-action-hover",
  secondary: "border-line-strong bg-muted text-ink enabled:hover:bg-hover",
  ghost: "border-transparent text-ink-muted enabled:hover:bg-hover enabled:hover:text-ink",
  danger: "border-transparent bg-danger text-on-action enabled:hover:bg-danger-hover",
  dangerQuiet: "border-line-strong bg-surface text-danger enabled:hover:bg-danger-soft",
};

const SIZES = {
  md: "min-h-8 px-3 py-1 max-md:min-h-11",
  lg: "min-h-10 px-4 py-2 max-md:min-h-11",
};

type Look = { variant?: keyof typeof VARIANTS; size?: keyof typeof SIZES; icon?: LucideIcon };

function Content({ icon: Icon, children }: { icon?: LucideIcon; children: ReactNode }) {
  return (
    <>
      {Icon && <Icon aria-hidden className="size-4 shrink-0" strokeWidth={1.5} />}
      {children}
    </>
  );
}

/** `busy` disables the button and shows a spinner over the label, so the width stays the same. */
export function Button({
  variant = "primary",
  size = "md",
  icon,
  busy = false,
  disabled,
  type = "button",
  className = "",
  children,
  ...rest
}: Look & { busy?: boolean } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type={type}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      className={`${BASE} ${VARIANTS[variant]} ${SIZES[size]} ${className}`}
      {...rest}
    >
      <span className={`inline-flex items-center gap-2 ${busy ? "opacity-0" : ""}`}>
        <Content icon={icon}>{children}</Content>
      </span>
      {busy && <LoaderCircle aria-hidden className="absolute size-4 animate-spin" />}
    </button>
  );
}

/** A link that looks like a secondary button. */
export function ButtonLink({
  href,
  icon,
  children,
}: {
  href: string;
  icon?: LucideIcon;
  children: ReactNode;
}) {
  return (
    <Link
      href={href}
      className={`${BASE} ${SIZES.md} border-line-strong bg-muted text-ink hover:bg-hover`}
    >
      <Content icon={icon}>{children}</Content>
    </Link>
  );
}

export function IconButton({
  icon: Icon,
  label,
  ...rest
}: { icon: LucideIcon; label: string } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return (
    <button
      type="button"
      aria-label={label}
      title={label}
      className={`${BASE} ${VARIANTS.ghost} size-8 shrink-0 max-md:size-11`}
      {...rest}
    >
      <Icon aria-hidden className="size-4" strokeWidth={1.5} />
    </button>
  );
}
