"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Button, Field, Input, Mono, Notice, PasswordInput, Well } from "@/components/ui";
import { send } from "@/lib/client";

type Login = { username: string; password: string };

export function LoginForm({ expired, testLogin }: { expired: boolean; testLogin: Login | null }) {
  const router = useRouter();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function signIn(login: Login) {
    setBusy(true);
    setError(null);
    const outcome = await send("POST", "/bff/session", login);
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setPassword("");
    router.replace("/");
    router.refresh();
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void signIn({ username, password });
  }

  function signInAsTester(login: Login) {
    setUsername(login.username);
    setPassword(login.password);
    void signIn(login);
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
      {testLogin && (
        <Well label="Test login">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span>
              Username <Mono>{testLogin.username}</Mono>
              <br />
              Password <Mono>{testLogin.password}</Mono>
            </span>
            <Button variant="secondary" disabled={busy} onClick={() => signInAsTester(testLogin)}>
              Use test login
            </Button>
          </div>
        </Well>
      )}
    </form>
  );
}
