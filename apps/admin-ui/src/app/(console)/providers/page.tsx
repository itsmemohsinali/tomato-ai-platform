import { Card, Columns, Notice, PageHeader, Stack, Table, Td, Badge } from "@/components/ui";
import { controlPlane } from "@/lib/api";
import { mockProviders } from "@/lib/config";
import type { Provider, ProviderStatus } from "@/lib/types";

import { ProviderCheckButton } from "./provider-check-button";

const LABELS: Record<string, string> = {
  openai: "OpenAI",
  anthropic: "Anthropic",
  gemini: "Google Gemini",
};

const STATUS: Record<
  ProviderStatus,
  { tone: "success" | "warning" | "danger" | "neutral"; label: string; meaning: string }
> = {
  ready: {
    tone: "success",
    label: "Ready",
    meaning: "The key is set and recent calls are not failing.",
  },
  paused: {
    tone: "warning",
    label: "Paused",
    meaning: "The provider said we are sending too much. It resumes by itself.",
  },
  failing: {
    tone: "danger",
    label: "Failing",
    meaning: "Recent calls failed, so requests go to other providers for now.",
  },
  no_key: { tone: "warning", label: "No key", meaning: "Not used until a key is added." },
  disabled: { tone: "neutral", label: "Turned off", meaning: "Turned off in the model list." },
  unknown: { tone: "neutral", label: "Unknown", meaning: "The gateway did not answer." },
};

function KeyText({ hasKey }: { hasKey: boolean | null }) {
  return <>{hasKey === null ? "unknown" : hasKey ? "set" : "missing"}</>;
}

function usd(price: string): string {
  return `$${Number(price).toFixed(2)}`;
}

export default async function ProvidersPage() {
  const { providers } = await controlPlane<{ providers: Provider[] }>("/providers");
  const isMock = mockProviders();

  return (
    <>
      <PageHeader
        title="AI providers"
        description="Which AI companies are connected, and whether they work right now."
      />
      <Stack>
        <Columns count={3}>
          {providers.map((provider) => {
            const status = STATUS[provider.status];
            return (
              <Card
                key={provider.name}
                title={LABELS[provider.name] ?? provider.name}
                actions={<Badge tone={status.tone}>{status.label}</Badge>}
              >
                <div className="space-y-3">
                  <p className="text-sm text-ink-muted">{status.meaning}</p>
                  <p className="text-sm">
                    API key: <KeyText hasKey={provider.has_key} />
                    {isMock && provider.has_key && " (mock)"}
                    <br />
                    Calls go to: {provider.host}
                  </p>
                  {provider.has_key && <ProviderCheckButton name={provider.name} />}
                </div>
              </Card>
            );
          })}
        </Columns>
        <Card title="Models">
          <Table
            head={[
              "Model",
              "Provider",
              "Size",
              { label: "Input / 1M tokens", numeric: true },
              { label: "Output / 1M tokens", numeric: true },
              "Status",
            ]}
          >
            {providers.flatMap((provider) =>
              provider.models.map((model) => (
                <tr key={model.id}>
                  <Td look="strong">{model.model}</Td>
                  <Td>{LABELS[provider.name] ?? provider.name}</Td>
                  <Td>{model.tier}</Td>
                  <Td numeric>{usd(model.price_input_usd_per_mtok)}</Td>
                  <Td numeric>{usd(model.price_output_usd_per_mtok)}</Td>
                  <Td>
                    {model.is_enabled ? (
                      <Badge tone={STATUS[provider.status].tone}>
                        {STATUS[provider.status].label}
                      </Badge>
                    ) : (
                      <Badge>Turned off</Badge>
                    )}
                  </Td>
                </tr>
              )),
            )}
          </Table>
        </Card>
        <Notice role="note">
          To add or change a key, set <code>TOMATO_PROVIDER_API_KEYS__OPENAI</code> (or{" "}
          <code>__ANTHROPIC</code>, <code>__GEMINI</code>) in the server&apos;s <code>.env</code>{" "}
          and restart the gateway. Keys are never shown here.
        </Notice>
      </Stack>
    </>
  );
}
