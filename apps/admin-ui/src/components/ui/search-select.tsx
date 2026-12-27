"use client";

import { ChevronDown } from "lucide-react";
import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";

import { Input } from "./form";

export type Choice = { id: string; name: string };

const SEARCH_DELAY_MS = 200;

/**
 * A select for lists too long to load: it shows the first choices, and typing asks `search`
 * for the matching ones. `emptyChoice` is the entry that stands for no selection.
 */
export function SearchSelect({
  label,
  selected,
  choices,
  emptyChoice,
  search,
  onChoose,
}: {
  label: string;
  selected: Choice | undefined;
  choices: Choice[];
  emptyChoice?: string;
  search: (text: string) => Promise<Choice[]>;
  onChoose: (choice: Choice | undefined) => void;
}) {
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [found, setFound] = useState<Choice[] | null>(null);
  const [active, setActive] = useState(0);
  const latest = useRef(0);
  const timer = useRef<number | undefined>(undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  const matches = found ?? choices;
  const options: (Choice | undefined)[] = emptyChoice && !text ? [undefined, ...matches] : matches;

  function close() {
    window.clearTimeout(timer.current);
    latest.current += 1;
    setOpen(false);
    setText("");
    setFound(null);
    setActive(0);
  }

  function type(value: string) {
    setOpen(true);
    setText(value);
    setActive(0);
    window.clearTimeout(timer.current);
    // An answer to an older text must not replace the answer to a newer one.
    const request = (latest.current += 1);
    if (!value.trim()) {
      setFound(null);
      return;
    }
    timer.current = window.setTimeout(async () => {
      const result = await search(value.trim());
      if (request === latest.current) {
        setFound(result);
      }
    }, SEARCH_DELAY_MS);
  }

  function choose(choice: Choice | undefined) {
    close();
    onChoose(choice);
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (!open) {
        setOpen(true);
      } else if (options.length > 0) {
        const step = event.key === "ArrowDown" ? 1 : -1;
        setActive((active + step + options.length) % options.length);
      }
    } else if (event.key === "Enter" && open) {
      event.preventDefault();
      if (active < options.length) {
        choose(options[active]);
      }
    } else if (event.key === "Escape" && open) {
      event.preventDefault();
      close();
    }
  }

  return (
    <span className="relative block">
      <Input
        role="combobox"
        aria-label={label}
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        aria-activedescendant={open && options.length > 0 ? `${listId}-${active}` : undefined}
        autoComplete="off"
        className="truncate pr-8"
        value={open ? text : (selected?.name ?? emptyChoice ?? "")}
        placeholder="Type to search"
        onClick={() => setOpen(true)}
        onChange={(event) => type(event.target.value)}
        onKeyDown={onKeyDown}
        onBlur={close}
      />
      <ChevronDown
        aria-hidden
        className="pointer-events-none absolute top-1/2 right-2 size-4 -translate-y-1/2 text-ink-muted"
        strokeWidth={1.5}
      />
      {open && (
        <ul
          id={listId}
          role="listbox"
          aria-label={label}
          className="absolute top-full right-0 left-0 z-20 mt-1 max-h-72 overflow-y-auto rounded-md border border-line bg-surface p-1 text-sm shadow-menu"
        >
          {options.map((choice, index) => (
            <li
              key={choice?.id ?? "none"}
              id={`${listId}-${index}`}
              role="option"
              aria-selected={choice?.id === selected?.id}
              // Keeps the focus in the input, so its blur does not close the list first.
              onMouseDown={(event) => event.preventDefault()}
              onMouseEnter={() => setActive(index)}
              onClick={() => choose(choice)}
              className={`flex min-h-8 cursor-pointer items-center rounded-sm px-2 break-words max-md:min-h-11 ${
                index === active ? "bg-hover" : ""
              } ${choice?.id === selected?.id ? "font-medium" : ""}`}
            >
              {choice?.name ?? emptyChoice}
            </li>
          ))}
          {options.length === 0 && <li className="px-2 py-1.5 text-ink-muted">Nothing found.</li>}
        </ul>
      )}
    </span>
  );
}
