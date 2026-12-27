"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  Button,
  Card,
  Checkbox,
  Columns,
  ConfirmButton,
  Disclosure,
  Field,
  FormMessage,
  Input,
  Mono,
  Select,
  type Message,
} from "@/components/ui";
import { send } from "@/lib/client";
import type { Deployment, RoutePolicy } from "@/lib/types";

const DEFAULT_SAMPLE_RATE = 0.1;

/** A whole number kept in the policy in smaller units, such as seconds stored as milliseconds. */
function NumberField({
  label,
  value,
  unit = 1,
  min = 1,
  max,
  optional = false,
  onChange,
}: {
  label: string;
  value: number | null;
  unit?: number;
  min?: number;
  max?: number;
  optional?: boolean;
  onChange: (value: number | null) => void;
}) {
  return (
    <Field label={label}>
      <Input
        type="number"
        min={min}
        max={max}
        step="any"
        required={!optional}
        placeholder={optional ? "no limit" : undefined}
        defaultValue={value === null ? "" : value / unit}
        onChange={(event) =>
          onChange(event.target.value === "" ? null : Math.round(Number(event.target.value) * unit))
        }
      />
    </Field>
  );
}

/** What the folded settings are now, so nothing important is out of sight. */
function summaryOf({ candidates, max_attempts, total_deadline_ms, ...rest }: RoutePolicy): string {
  return [
    candidates.length > 0 ? `Models: ${candidates.join(", ")}` : "All models",
    `${max_attempts} ${max_attempts === 1 ? "try" : "tries"}`,
    `${total_deadline_ms / 1000} s at most`,
    rest.max_output_tokens === null
      ? "any answer length"
      : `answers up to ${rest.max_output_tokens} tokens`,
    ...(rest.strict_model ? ["never switches model"] : []),
    rest.shadow ? `testing ${rest.shadow.deployment}` : "no background test",
  ].join(" · ");
}

/** One route as a form: the three choices people make, with the rest under "More settings". */
export function RouteForm({
  teamId,
  name,
  policy,
  deployments,
  onClose,
}: {
  teamId: string;
  /** Empty for a new route, which then asks for a name. */
  name: string;
  policy: RoutePolicy;
  deployments: Deployment[];
  onClose?: () => void;
}) {
  const router = useRouter();
  const isNew = name === "";
  const [routeName, setRouteName] = useState(name);
  const [draft, setDraft] = useState(policy);
  const [message, setMessage] = useState<Message | null>(null);
  const [busy, setBusy] = useState(false);
  const { cache, guardrails, shadow } = draft;

  function change(fields: Partial<RoutePolicy>) {
    setDraft((current) => ({ ...current, ...fields }));
  }

  /** A required number: an emptied field keeps the last value until something is typed. */
  function setNumber(
    field: "max_attempts" | "total_deadline_ms" | "per_attempt_timeout_ms" | "ttft_timeout_ms",
  ) {
    return (value: number | null) => value !== null && change({ [field]: value });
  }

  function toggleModel(id: string, allowed: boolean) {
    change({
      candidates: allowed
        ? [...draft.candidates, id]
        : draft.candidates.filter((candidate) => candidate !== id),
    });
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    const outcome = await send(
      "PUT",
      `/bff/cp/teams/${teamId}/routes/${encodeURIComponent(routeName)}`,
      draft,
    );
    setBusy(false);
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    setMessage({ tone: "info", text: "Saved." });
    onClose?.();
    router.refresh();
  }

  async function remove() {
    const outcome = await send(
      "DELETE",
      `/bff/cp/teams/${teamId}/routes/${encodeURIComponent(name)}`,
    );
    if (!outcome.ok) {
      setMessage({ tone: "error", text: outcome.message });
      return;
    }
    router.refresh();
  }

  return (
    <Card headingLevel="h3" title={isNew ? "New route" : name}>
      <form onSubmit={save} className="space-y-3">
        {isNew && (
          <Field label="Route name" hint="Small letters, numbers and dashes, such as live-chat.">
            <Input
              required
              maxLength={64}
              value={routeName}
              onChange={(event) => setRouteName(event.target.value)}
              placeholder="live-chat"
            />
          </Field>
        )}
        <Columns count={2}>
          <Field label="Pick the model that is">
            <Select
              value={draft.strategy}
              onChange={(event) =>
                change({ strategy: event.target.value as RoutePolicy["strategy"] })
              }
            >
              <option value="cheapest">Cheapest</option>
              <option value="fastest">Fastest</option>
              <option value="best_quality">Best quality</option>
            </Select>
          </Field>
          <Field label="Phone numbers, emails and IDs">
            <Select
              value={guardrails.pii_mode}
              onChange={(event) =>
                change({
                  guardrails: {
                    ...guardrails,
                    pii_mode: event.target.value as RoutePolicy["guardrails"]["pii_mode"],
                  },
                })
              }
            >
              <option value="redact">Hide them from the model</option>
              <option value="block">Refuse the request</option>
            </Select>
          </Field>
        </Columns>
        <Checkbox
          checked={cache.enabled}
          onChange={(event) => change({ cache: { ...cache, enabled: event.target.checked } })}
        >
          Reuse the answer when the same question comes again (saves money)
        </Checkbox>
        <Checkbox
          checked={cache.enabled && cache.semantic}
          disabled={!cache.enabled}
          onChange={(event) => change({ cache: { ...cache, semantic: event.target.checked } })}
        >
          Also when it is asked in slightly different words
        </Checkbox>

        <Disclosure label="More settings" summary={summaryOf(draft)}>
          <div className="space-y-4">
            <fieldset>
              <legend className="mb-1 text-xs font-medium">
                Allowed models (none ticked means all)
              </legend>
              <Columns count={2}>
                {deployments.map((deployment) => (
                  <Checkbox
                    key={deployment.id}
                    checked={draft.candidates.includes(deployment.id)}
                    onChange={(event) => toggleModel(deployment.id, event.target.checked)}
                  >
                    <Mono>{deployment.id}</Mono>
                  </Checkbox>
                ))}
              </Columns>
            </fieldset>
            <Columns count={2}>
              <NumberField
                label="Tries before giving up"
                max={10}
                value={draft.max_attempts}
                onChange={setNumber("max_attempts")}
              />
              <NumberField
                label="Longest answer (tokens)"
                optional
                value={draft.max_output_tokens}
                onChange={(value) => change({ max_output_tokens: value })}
              />
              <NumberField
                label="Whole request, at most (seconds)"
                unit={1000}
                min={0.001}
                value={draft.total_deadline_ms}
                onChange={setNumber("total_deadline_ms")}
              />
              <NumberField
                label="One try, at most (seconds)"
                unit={1000}
                min={0.001}
                value={draft.per_attempt_timeout_ms}
                onChange={setNumber("per_attempt_timeout_ms")}
              />
              <NumberField
                label="First word, at most (seconds)"
                unit={1000}
                min={0.001}
                value={draft.ttft_timeout_ms}
                onChange={setNumber("ttft_timeout_ms")}
              />
              <NumberField
                label="Keep saved answers for (minutes)"
                unit={60}
                max={10080}
                value={cache.ttl_s}
                onChange={(value) =>
                  value !== null && change({ cache: { ...cache, ttl_s: value } })
                }
              />
              <Field label="How alike two wordings must be (%)">
                <Input
                  type="number"
                  min={80}
                  max={100}
                  step="any"
                  required
                  defaultValue={Number((cache.threshold * 100).toFixed(2))}
                  onChange={(event) =>
                    event.target.value !== "" &&
                    change({ cache: { ...cache, threshold: Number(event.target.value) / 100 } })
                  }
                />
              </Field>
              <Field label="Test another model in the background">
                <Select
                  value={shadow?.deployment ?? ""}
                  onChange={(event) =>
                    change({
                      shadow: event.target.value
                        ? {
                            deployment: event.target.value,
                            sample_rate: shadow?.sample_rate ?? DEFAULT_SAMPLE_RATE,
                          }
                        : null,
                    })
                  }
                >
                  <option value="">Off</option>
                  {deployments.map((deployment) => (
                    <option key={deployment.id} value={deployment.id}>
                      {deployment.id}
                    </option>
                  ))}
                </Select>
              </Field>
              {shadow && (
                <Field label="Requests to copy (%)">
                  <Input
                    type="number"
                    min={0}
                    max={100}
                    step="any"
                    required
                    defaultValue={Number((shadow.sample_rate * 100).toFixed(4))}
                    onChange={(event) =>
                      change({
                        shadow: { ...shadow, sample_rate: Number(event.target.value) / 100 },
                      })
                    }
                  />
                </Field>
              )}
            </Columns>
            <div className="space-y-2">
              <Checkbox
                checked={draft.strict_model}
                onChange={(event) => change({ strict_model: event.target.checked })}
              >
                If the app asks for one exact model, never switch to another
              </Checkbox>
              <Checkbox
                checked={guardrails.schema_repair}
                onChange={(event) =>
                  change({ guardrails: { ...guardrails, schema_repair: event.target.checked } })
                }
              >
                Try once to repair a broken JSON answer
              </Checkbox>
              <Checkbox
                checked={cache.allow_high_temperature}
                onChange={(event) =>
                  change({ cache: { ...cache, allow_high_temperature: event.target.checked } })
                }
              >
                Reuse answers even for creative requests (high temperature)
              </Checkbox>
            </div>
          </div>
        </Disclosure>

        <FormMessage message={message} />
        <div className="flex gap-2">
          <Button type="submit" busy={busy}>
            Save
          </Button>
          {isNew && (
            <Button variant="secondary" onClick={onClose}>
              Cancel
            </Button>
          )}
          {!isNew && name !== "default" && (
            <ConfirmButton
              label="Delete"
              title={`Delete route "${name}"?`}
              confirmLabel="Delete route"
              onConfirm={remove}
            >
              Requests that name it will then fail.
            </ConfirmButton>
          )}
        </div>
      </form>
    </Card>
  );
}
