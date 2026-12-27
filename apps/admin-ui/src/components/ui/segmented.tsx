import Link from "next/link";

/** A row of links where one is the current choice. */
export function Segmented({
  label,
  options,
}: {
  label: string;
  options: { label: string; href: string; current: boolean }[];
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="flex rounded-sm border border-line-strong bg-muted p-0.5 text-control"
    >
      {options.map((option) => (
        <Link
          key={option.href}
          href={option.href}
          aria-current={option.current ? "true" : undefined}
          className={`flex h-[26px] items-center rounded-sm px-2.5 transition-colors duration-150 max-md:h-10 ${
            option.current
              ? "bg-surface font-medium text-action shadow-card"
              : "text-ink-muted hover:text-ink"
          }`}
        >
          {option.label}
        </Link>
      ))}
    </div>
  );
}
