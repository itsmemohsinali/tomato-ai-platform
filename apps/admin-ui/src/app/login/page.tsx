import { ChartLine, Route, Wallet, type LucideIcon } from "lucide-react";

import { Brand, Muted } from "@/components/ui";
import { testLogin } from "@/lib/config";

import { GatewayArt } from "./gateway-art";
import { LoginForm } from "./login-form";

const FEATURES: { icon: LucideIcon; title: string; text: string }[] = [
  { icon: Route, title: "Keeps answering", text: "Falls back when a provider fails." },
  { icon: Wallet, title: "Spend in control", text: "Monthly ₹ budgets for every team." },
  { icon: ChartLine, title: "Nothing hidden", text: "One trace for every request." },
];

export default async function LoginPage({ searchParams }: PageProps<"/login">) {
  const { expired } = await searchParams;
  return (
    <main className="grid min-h-dvh lg:grid-cols-[minmax(26rem,2fr)_3fr]">
      <div className="flex flex-col bg-surface p-5 lg:p-8">
        <Brand />
        <div className="m-auto w-full max-w-sm py-8">
          <h1 className="text-title font-medium">Welcome back</h1>
          <Muted>Sign in to manage teams, budgets, prompts and traces.</Muted>
          <div className="mt-5">
            <LoginForm expired={expired === "1"} testLogin={testLogin()} />
          </div>
        </div>
      </div>
      <aside className="hidden flex-col items-center justify-center gap-6 border-l border-line bg-sidebar p-8 lg:flex">
        <GatewayArt />
        <h2 className="text-center text-title font-medium">
          One gateway for every model your teams use
        </h2>
        <ul className="grid w-full max-w-2xl grid-cols-3 gap-3">
          {FEATURES.map(({ icon: Icon, title, text }) => (
            <li key={title} className="rounded-md border border-line bg-surface p-4 shadow-card">
              <Icon aria-hidden className="mb-2 size-5 text-brand" strokeWidth={1.5} />
              <div className="font-medium">{title}</div>
              <div className="text-xs text-ink-muted">{text}</div>
            </li>
          ))}
        </ul>
      </aside>
    </main>
  );
}
