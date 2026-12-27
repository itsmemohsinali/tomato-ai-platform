"use client";

import { Play } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import {
  Button,
  Checkbox,
  Columns,
  Field,
  Mono,
  Muted,
  Notice,
  Select,
  Textarea,
} from "@/components/ui";
import { send } from "@/lib/client";
import type { Dataset, Deployment, EvalRun, PromptSummary } from "@/lib/types";

const MAX_CHOICES = 4;
const DEFAULT_SCORER = JSON.stringify(
  { type: "json_fields_match", fields: ["decision", "amount_inr"] },
  null,
  2,
);

function toggle(values: string[], value: string): string[] {
  return values.includes(value) ? values.filter((item) => item !== value) : [...values, value];
}

export function NewRunForm({
  datasets,
  prompts,
  deployments,
}: {
  datasets: Dataset[];
  prompts: PromptSummary[];
  deployments: Deployment[];
}) {
  const router = useRouter();
  const [datasetId, setDatasetId] = useState(datasets[0]?.id ?? "");
  const [promptId, setPromptId] = useState(prompts[0]?.id ?? "");
  const [versions, setVersions] = useState<string[]>([]);
  const [chosen, setChosen] = useState<string[]>([]);
  const [scorer, setScorer] = useState(DEFAULT_SCORER);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (datasets.length === 0 || prompts.length === 0) {
    return <Muted>A run needs a dataset and a prompt with at least one version.</Muted>;
  }
  const latest = prompts.find((prompt) => prompt.id === promptId)?.latest_version ?? 0;
  const versionChoices = Array.from({ length: latest }, (_, index) => String(latest - index));

  async function submit(event: FormEvent) {
    event.preventDefault();
    let scorerConfig: unknown;
    try {
      scorerConfig = JSON.parse(scorer);
    } catch {
      setError("The scorer is not valid JSON.");
      return;
    }
    setBusy(true);
    setError(null);
    const outcome = await send<EvalRun>("POST", "/bff/cp/eval-runs", {
      dataset_id: datasetId,
      prompt_id: promptId,
      versions: versions.map(Number),
      deployments: chosen,
      scorer: scorerConfig,
    });
    setBusy(false);
    if (!outcome.ok) {
      setError(outcome.message);
      return;
    }
    router.push(`/evals/${outcome.data.id}`);
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <Columns count={2}>
        <Field label="Dataset">
          <Select value={datasetId} onChange={(e) => setDatasetId(e.target.value)}>
            {datasets.map((dataset) => (
              <option key={dataset.id} value={dataset.id}>
                {dataset.name} ({dataset.items} items)
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Prompt">
          <Select
            value={promptId}
            onChange={(e) => {
              setPromptId(e.target.value);
              setVersions([]);
            }}
          >
            {prompts.map((prompt) => (
              <option key={prompt.id} value={prompt.id}>
                {prompt.name}
              </option>
            ))}
          </Select>
        </Field>
      </Columns>
      <fieldset>
        <legend className="mb-1 text-xs font-medium">Versions (up to {MAX_CHOICES})</legend>
        <div className="flex flex-wrap gap-x-4 gap-y-1">
          {versionChoices.map((version) => (
            <Checkbox
              key={version}
              checked={versions.includes(version)}
              disabled={!versions.includes(version) && versions.length >= MAX_CHOICES}
              onChange={() => setVersions(toggle(versions, version))}
            >
              v{version}
            </Checkbox>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-1 text-xs font-medium">Models (up to {MAX_CHOICES})</legend>
        <div className="grid gap-1 sm:grid-cols-2">
          {deployments.map((deployment) => (
            <Checkbox
              key={deployment.id}
              checked={chosen.includes(deployment.id)}
              disabled={!chosen.includes(deployment.id) && chosen.length >= MAX_CHOICES}
              onChange={() => setChosen(toggle(chosen, deployment.id))}
            >
              <Mono>{deployment.id}</Mono>
            </Checkbox>
          ))}
        </div>
      </fieldset>
      <Field
        label="Scorer"
        hint="exact_match · json_fields_match (fields, tolerance) · regex (pattern) · numeric_tolerance (tolerance)"
      >
        <Textarea code value={scorer} onChange={(e) => setScorer(e.target.value)} rows={4} />
      </Field>
      {error && <Notice tone="error">{error}</Notice>}
      <Button
        type="submit"
        busy={busy}
        disabled={versions.length === 0 || chosen.length === 0}
        icon={Play}
      >
        Start run ({versions.length * chosen.length} variants)
      </Button>
    </form>
  );
}
