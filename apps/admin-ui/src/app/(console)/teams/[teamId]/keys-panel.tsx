"use client";

import { Plus } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { IssuedKeyPanel } from "@/components/issued-key";
import {
  Badge,
  Button,
  ConfirmButton,
  Field,
  FormRow,
  Input,
  KeyChip,
  Notice,
  Stack,
  Table,
  Td,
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
    return <span className="text-ink-muted">{apiKey.rpm_limit ?? "none"}</span>;
  }
  return (
    <div className="flex items-center gap-2">
      <Input
        aria-label={`Requests per minute for ${apiKey.name}`}
        type="number"
        min={1}
        max={1000000}
        value={value}
        onChange={(e) => setValue(e.target.value)}
        placeholder="none"
        className="max-w-28"
      />
      {changed && (
        <Button variant="secondary" onClick={save} busy={busy}>
          Save
        </Button>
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
    const outcome = await send("POST", `/bff/cp/keys/${key.id}/revoke`);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    router.refresh();
  }

  return (
    <Stack>
      {issued ? (
        <IssuedKeyPanel apiKey={issued} onDone={() => setIssued(null)} />
      ) : (
        <FormRow onSubmit={create}>
          <Field label="New key name" className="w-64">
            <Input
              required
              maxLength={200}
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="rotation-2027"
            />
          </Field>
          <Button type="submit" busy={busy} icon={Plus}>
            Create key
          </Button>
          <span className="text-xs text-ink-muted sm:pb-2">
            To rotate: create a new key, switch callers, then revoke the old one.
          </span>
        </FormRow>
      )}
      {error && <Notice tone="error">{error}</Notice>}
      <Table
        head={["Name", "Key", "Requests / min", "Created", "Expires", "Status", ""]}
        empty={keys.length === 0 && "No keys yet. Create one above."}
      >
        {keys.map((key) => (
          <tr key={key.id}>
            <Td look="strong">{key.name}</Td>
            <Td>
              <KeyChip>tmt_live_…{key.last4}</KeyChip>
            </Td>
            <Td>
              <RpmCell apiKey={key} onError={setError} />
            </Td>
            <Td look="muted">{formatTime(key.created_at)}</Td>
            <Td look="muted">{formatTime(key.expires_at)}</Td>
            <Td title={key.revoked_at ? `Revoked ${formatTime(key.revoked_at)}` : undefined}>
              {key.revoked_at ? (
                <Badge tone="danger">revoked</Badge>
              ) : (
                <Badge tone="success">active</Badge>
              )}
            </Td>
            <Td>
              {!key.revoked_at && (
                <ConfirmButton
                  label="Revoke"
                  title={`Revoke "${key.name}" (…${key.last4})?`}
                  confirmLabel="Revoke key"
                  onConfirm={() => revoke(key)}
                >
                  Requests with it fail from the next one.
                </ConfirmButton>
              )}
            </Td>
          </tr>
        ))}
      </Table>
    </Stack>
  );
}
