"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
import { send } from "@/lib/client";

export function LoginForm({ expired }: { expired: boolean }) {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const outcome = await send("POST", "/bff/session", { username, password });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setPassword("");
    router.replace("/");
    router.refresh();
  }

  return (
    <form onSubmit={submit} className="space-y-4">
      {expired && <Notice tone="warn">Your session ended. Sign in again.</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
      <div>
        <label htmlFor="username" className="mb-1 block text-sm font-medium">
          Username
        </label>
        <input
          id="username"
          type="text"
          autoComplete="username"
          required
          value={username}
          onChange={(event) => setUsername(event.target.value)}
          className={inputClass}
        />
      </div>
      <div>
        <label htmlFor="password" className="mb-1 block text-sm font-medium">
          Password
        </label>
        <input
          id="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          className={inputClass}
        />
      </div>
      <button
        type="submit"
        disabled={busy || !username || !password}
        className={`${buttonClass} w-full`}
      >
        {busy ? "Checking…" : "Sign in"}
      </button>
    </form>
  );
}
