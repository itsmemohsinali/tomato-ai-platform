/** The logo mark and name; `nameClassName` lets the sidebar hide the name when it is narrow. */
export function Brand({ nameClassName = "" }: { nameClassName?: string }) {
  return (
    <span className="flex items-center gap-2">
      <svg aria-hidden viewBox="0 0 24 24" className="size-6 shrink-0">
        <ellipse cx="12" cy="14" rx="10" ry="8.5" className="fill-brand" />
        <path
          d="M12 8.5 7.5 10l1.3-3.2L6 5.2l4.3.1L12 1.8l1.7 3.5 4.3-.1-2.8 1.6 1.3 3.2z"
          className="fill-success"
        />
      </svg>
      <span className={`text-base font-semibold whitespace-nowrap ${nameClassName}`}>
        Tomato Admin
      </span>
    </span>
  );
}
