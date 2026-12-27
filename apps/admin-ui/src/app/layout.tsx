import type { Metadata } from "next";
import { cookies } from "next/headers";

import { THEME_COOKIE, themeOf } from "@/lib/theme";

import "./globals.css";

export const metadata: Metadata = {
  title: "Tomato AI Platform · Admin",
  description: "Admin console of the Tomato LLM gateway",
};

export default async function RootLayout({ children }: LayoutProps<"/">) {
  // Set on the server, so a page never flashes in the other theme first.
  const theme = themeOf((await cookies()).get(THEME_COOKIE)?.value);
  return (
    <html lang="en" className="h-full" data-theme={theme}>
      <body className="min-h-full font-sans">{children}</body>
    </html>
  );
}
