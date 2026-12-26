"use client";

import { useRouter } from "next/navigation";
import { useState, type FormEvent } from "react";

import { Notice, buttonClass, inputClass } from "@/components/ui";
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
    return (
      <p className="text-sm text-stone-500">
        A run needs a dataset and a prompt with at least one version.
      </p>
    );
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
    <form onSubmit={submit} className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Dataset</span>
          <select
            value={datasetId}
            onChange={(e) => setDatasetId(e.target.value)}
            className={inputClass}
          >
            {datasets.map((dataset) => (
              <option key={dataset.id} value={dataset.id}>
                {dataset.name} ({dataset.items} items)
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <span className="mb-1 block text-stone-500">Prompt</span>
          <select
            value={promptId}
            onChange={(e) => {
              setPromptId(e.target.value);
              setVersions([]);
            }}
            className={inputClass}
          >
            {prompts.map((prompt) => (
              <option key={prompt.id} value={prompt.id}>
                {prompt.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <fieldset>
        <legend className="mb-1 text-sm text-stone-500">Versions (up to {MAX_CHOICES})</legend>
        <div className="flex flex-wrap gap-3">
          {versionChoices.map((version) => (
            <label key={version} className="flex items-center gap-1.5 text-sm">
              <input
                type="checkbox"
                checked={versions.includes(version)}
                disabled={!versions.includes(version) && versions.length >= MAX_CHOICES}
                onChange={() => setVersions(toggle(versions, version))}
              />
              v{version}
            </label>
          ))}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-1 text-sm text-stone-500">Models (up to {MAX_CHOICES})</legend>
        <div className="grid gap-1 sm:grid-cols-2">
          {deployments.map((deployment) => (
            <label key={deployment.id} className="flex items-center gap-1.5 text-sm">
              <input
                type="checkbox"
                checked={chosen.includes(deployment.id)}
                disabled={!chosen.includes(deployment.id) && chosen.length >= MAX_CHOICES}
                onChange={() => setChosen(toggle(chosen, deployment.id))}
              />
              <span className="font-mono text-xs">{deployment.id}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <label className="block text-sm">
        <span className="mb-1 block text-stone-500">Scorer</span>
        <textarea
          value={scorer}
          onChange={(e) => setScorer(e.target.value)}
          rows={4}
          spellCheck={false}
          className={`${inputClass} font-mono text-xs`}
        />
        <span className="mt-1 block text-xs text-stone-500">
          exact_match · json_fields_match (fields, tolerance) · regex (pattern) · numeric_tolerance
          (tolerance)
        </span>
      </label>
      {error && <Notice tone="error">{error}</Notice>}
      <button
        type="submit"
        disabled={busy || versions.length === 0 || chosen.length === 0}
        className={buttonClass}
      >
        Start run ({versions.length * chosen.length} variants)
      </button>
    </form>
  );
}
