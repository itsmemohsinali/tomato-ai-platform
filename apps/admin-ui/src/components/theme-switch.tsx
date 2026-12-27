"use client";

import { SunMoon } from "lucide-react";

import { THEME_COOKIE, themeOf, type Theme } from "@/lib/theme";

const YEAR_S = 365 * 24 * 3600;

function shownTheme(): Theme {
  const picked = themeOf(document.documentElement.dataset.theme);
  return picked ?? (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
}

/** Switches between light and dark at once, and remembers the choice for the next visit. */
export function ThemeSwitch({ className, textClass }: { className: string; textClass: string }) {
  function flip() {
    const next: Theme = shownTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    document.cookie = `${THEME_COOKIE}=${next}; path=/; max-age=${YEAR_S}; samesite=lax`;
  }

  return (
    <button type="button" title="Light / dark mode" onClick={flip} className={className}>
      <SunMoon aria-hidden className="size-4 shrink-0" strokeWidth={1.5} />
      <span className={textClass}>Light / dark mode</span>
    </button>
  );
}
