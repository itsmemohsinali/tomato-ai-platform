"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";

export function LoginForm({ expired }: { expired: boolean }) {
  const router = useRouter();
  const [token, setToken] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const outcome = await send("POST", "/bff/session", { token });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setToken("");
    router.replace("/");
    router.refresh();
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      {expired && <Notice tone="warn">Your session ended. Sign in again.</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
      <div>
        <label htmlFor="token" className="mb-1 block text-sm font-medium">
          Admin token
        </label>
        <input
          id="token"
          type="password"
          autoComplete="current-password"
          required
          value={token}
          onChange={(event) => setToken(event.target.value)}
          className={inputClass}
        />
        <p className="mt-1 text-xs text-stone-500">
          The control plane&apos;s <code>TOMATO_ADMIN_TOKEN</code>. It is kept in an httpOnly cookie
          and never reaches page scripts.
        </p>
      </div>
      <button type="submit" disabled={busy || !token} className={`${buttonClass} w-full`}>
        {busy ? "Checking…" : "Sign in"}
      </button>
    </form>
  );
}
