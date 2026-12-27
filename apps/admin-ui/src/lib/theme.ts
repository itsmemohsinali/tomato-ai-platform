/** Holds the theme picked in the menu; without it the page follows the system. */
export const THEME_COOKIE = "tomato_theme";

export type Theme = "light" | "dark";

export function themeOf(value: string | undefined): Theme | undefined {
  return value === "light" || value === "dark" ? value : undefined;
}
