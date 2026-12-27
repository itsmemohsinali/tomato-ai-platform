"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Field, Input, Notice, PasswordInput } from "@/components/ui";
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
      {expired && <Notice tone="warning">Your session ended. Sign in again.</Notice>}
      {error && <Notice tone="error">{error}</Notice>}
      <Field label="Username">
        <Input
          type="text"
          autoComplete="username"
          required
          value={username}
          onChange={(event) => setUsername(event.target.value)}
        />
      </Field>
      <Field label="Password">
        <PasswordInput
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </Field>
      <Button
        type="submit"
        size="lg"
        busy={busy}
        disabled={!username || !password}
        className="w-full"
      >
        Sign in
      </Button>
    </form>
  );
}
