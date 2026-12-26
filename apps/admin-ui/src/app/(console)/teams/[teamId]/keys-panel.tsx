"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IssuedKeyPanel } from "@/components/issued-key";
import {
  Badge,
  Notice,
  Table,
  Td,
  buttonClass,
  dangerButtonClass,
  inputClass,
  secondaryButtonClass,
} from "@/components/ui";
import { send } from "@/lib/client";
import { formatTime } from "@/lib/format";
import type { ApiKey, IssuedKey } from "@/lib/types";

function RpmCell({ apiKey, onError }: { apiKey: ApiKey; onError: (text: string) => void }) {
  const router = useRouter();
  const [value, setValue] = useState(apiKey.rpm_limit?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const changed = value !== (apiKey.rpm_limit?.toString() ?? "");

  async function save() {
    setBusy(true);
    const outcome = await send("PUT", `/bff/cp/keys/${apiKey.id}/rpm`, {
      rpm_limit: value ? Number(value) : null,
    });
    setBusy(false);
    if (!outcome.ok) {
      onError(outcome.message);
      return;
    }
    router.refresh();
  }

  if (apiKey.revoked_at) {
    return <span className="text-stone-400">{apiKey.rpm_limit ?? "none"}</span>;
  }
  return (
    <div className="flex items-center gap-2">
      <label className="sr-only" htmlFor={`rpm-${apiKey.id}`}>
        Requests per minute for {apiKey.name}
      </label>
      <input
        id={`rpm-${apiKey.id}`}
        type="number"
        min={1}
        max={1000000}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        placeholder="none"
        className={`${inputClass} w-28`}
      />
      {changed && (
        <button type="button" onClick={save} disabled={busy} className={secondaryButtonClass}>
          Save
        </button>
      )}
    </div>
  );
}

export function KeysPanel({ teamId, keys }: { teamId: string; keys: ApiKey[] }) {
  const router = useRouter();
  const [name, setName] = useState("");
  const [issued, setIssued] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    const outcome = await send<IssuedKey>("POST", `/bff/cp/teams/${teamId}/keys`, { name });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    setIssued(outcome.data.api_key);
    setName("");
    router.refresh();
  }

  async function revoke(key: ApiKey) {
    if (
      !window.confirm(
        `Revoke "${key.name}" (…${key.last4})? Requests with it fail from the next one.`,
      )
    ) {
      return;
    }
    const outcome = await send("POST", `/bff/cp/keys/${key.id}/revoke`);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    router.refresh();
  }

  return (
    <div className="space-y-4">
      <Table
        head={["Name", "Key", "Requests / min", "Created", "Expires", "Status", ""]}
        empty={keys.length === 0}
      >
        {keys.map((key) => (
          <tr key={key.id}>
            <Td className="font-medium">{key.name}</Td>
            <Td className="font-mono text-xs">tmt_live_…{key.last4}</Td>
            <Td>
              <RpmCell apiKey={key} onError={setError} />
            </Td>
            <Td className="text-xs text-stone-500">{formatTime(key.created_at)}</Td>
            <Td className="text-xs text-stone-500">{formatTime(key.expires_at)}</Td>
            <Td>
              {key.revoked_at ? (
                <Badge tone="bad">revoked {formatTime(key.revoked_at)}</Badge>
              ) : (
                <Badge tone="good">active</Badge>
              )}
            </Td>
            <Td>
              {!key.revoked_at && (
                <button type="button" onClick={() => revoke(key)} className={dangerButtonClass}>
                  Revoke
                </button>
              )}
            </Td>
          </tr>
        ))}
      </Table>
      {error && <Notice tone="error">{error}</Notice>}
      {issued ? (
        <IssuedKeyPanel apiKey={issued} onDone={() => setIssued(null)} />
      ) : (
        <form onSubmit={create} className="flex flex-wrap items-end gap-3">
          <label className="text-sm">
            <span className="mb-1 block text-stone-500">New key name</span>
            <input
              required
              maxLength={200}
              value={name}
              onChange={(e) => setName(e.target.value)}
              className={`${inputClass} w-64`}
              placeholder="rotation-2027"
            />
          </label>
          <button type="submit" disabled={busy} className={buttonClass}>
            Create key
          </button>
          <span className="text-xs text-stone-500">
            To rotate: create a new key, switch callers, then revoke the old one.
          </span>
        </form>
      )}
    </div>
  );
}
