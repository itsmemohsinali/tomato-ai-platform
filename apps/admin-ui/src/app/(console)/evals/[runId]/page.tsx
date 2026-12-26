import Link from "next/link";
import { notFound } from "next/navigation";

import { BarSeriesChart } from "@/components/lazy-charts";
import { RunStatus } from "@/components/run-status";
import {
  Badge,
  Card,
  Mono,
  PageHeader,
  Stat,
  Table,
  Td,
  TextLink,
  secondaryButtonClass,
} from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import { formatInr, formatMs, formatPercent, formatTime } from "@/lib/format";
import { uuidOrUndefined } from "@/lib/params";
import type { EvalReport, ItemPage, PromptDetail, Variant } from "@/lib/types";

import { AutoRefresh } from "./auto-refresh";
import { PromoteWinner } from "./promote-winner";

const ITEMS_PAGE = 20;
const MICRO = 1_000_000;

async function load(runId: string): Promise<EvalReport> {
  try {
    return await controlPlane<EvalReport>(`/eval-runs/${encodeURIComponent(runId)}`);
  } catch (error) {
    if (error instanceof ApiError && (error.status === 404 || error.status === 422)) {
      notFound();
    }
    throw error;
  }
}

function variantName(variant: Variant): string {
  return `v${variant.prompt_version} · ${variant.deployment_id}`;
}

/** Best accuracy wins; cost per item breaks a tie. */
function winnerOf(variants: Variant[]): Variant | undefined {
  return [...variants]
    .filter((variant) => variant.accuracy !== null)
    .sort(
      (a, b) =>
        (b.accuracy ?? 0) - (a.accuracy ?? 0) ||
        (a.cost_per_item_micro_inr ?? Infinity) - (b.cost_per_item_micro_inr ?? Infinity),
    )[0];
}

export default async function EvalRunPage({ params, searchParams }: PageProps<"/evals/[runId]">) {
  const { runId } = await params;
  const after = uuidOrUndefined((await searchParams).after);
  const report = await load(runId);
  const [items, prompt] = await Promise.all([
    controlPlane<ItemPage>(
      `/eval-runs/${report.id}/items?limit=${ITEMS_PAGE}${after ? `&after=${after}` : ""}`,
    ),
    controlPlane<PromptDetail>(`/prompts/${report.prompt_id}`),
  ]);
  const winner = report.status === "done" ? winnerOf(report.variants) : undefined;
  const chartRows = report.variants.map((variant) => ({
    variant: `v${variant.prompt_version} ${variant.deployment_id.split("/").pop()}`,
    accuracy: variant.accuracy === null ? 0 : Math.round(variant.accuracy * 1000) / 10,
    interval: [
      Math.round(((variant.accuracy ?? 0) - variant.accuracy_low) * 1000) / 10,
      Math.round((variant.accuracy_high - (variant.accuracy ?? 0)) * 1000) / 10,
    ],
    p50: Math.round(variant.p50_latency_ms ?? 0),
    p95: Math.round(variant.p95_latency_ms ?? 0),
    cost: (variant.cost_per_item_micro_inr ?? 0) / MICRO,
  }));
  const progress = report.expected_results ? report.completed_results / report.expected_results : 0;

  return (
    <>
      {report.status !== "done" && <AutoRefresh />}
      <PageHeader
        title={`Eval run · ${report.prompt_name}`}
        description={
          <>
            <Mono>{report.id}</Mono> · started {formatTime(report.created_at)} ·{" "}
            <TextLink href={`/evals?team=${report.team_id}`}>All runs</TextLink>
          </>
        }
      />
      <div className="space-y-6">
        <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
          <Stat
            label="Status"
            value={<RunStatus status={report.status} />}
            hint={
              report.finished_at
                ? `finished ${formatTime(report.finished_at)}`
                : "updates by itself"
            }
          />
          <Stat
            label="Progress"
            value={formatPercent(progress, 0)}
            hint={`${report.completed_results} of ${report.expected_results} results`}
          />
          <Stat label="Variants" value={report.variants.length} />
          <Stat
            label="Scorer"
            value={<span className="text-base">{String(report.scorer.type)}</span>}
          />
        </div>
        <Card title="Comparison">
          <Table
            head={[
              "Variant",
              "Accuracy",
              "95% interval",
              "Passed",
              "Errors",
              "p50",
              "p95",
              "Cost / item",
              "Total cost",
            ]}
          >
            {report.variants.map((variant) => (
              <tr
                key={variant.variant_id}
                className={variant === winner ? "bg-emerald-50/60" : undefined}
              >
                <Td className="font-medium">
                  {variantName(variant)} {variant === winner && <Badge tone="good">best</Badge>}
                </Td>
                <Td className="tabular-nums">{formatPercent(variant.accuracy)}</Td>
                <Td className="tabular-nums text-stone-500">
                  {formatPercent(variant.accuracy_low)} – {formatPercent(variant.accuracy_high)}
                </Td>
                <Td className="tabular-nums">
                  {variant.passes} / {variant.results}
                </Td>
                <Td className="tabular-nums">{variant.errors}</Td>
                <Td className="tabular-nums">{formatMs(variant.p50_latency_ms)}</Td>
                <Td className="tabular-nums">{formatMs(variant.p95_latency_ms)}</Td>
                <Td className="tabular-nums">
                  {variant.cost_per_item_micro_inr === null
                    ? "—"
                    : formatInr(variant.cost_per_item_micro_inr)}
                </Td>
                <Td className="tabular-nums">{formatInr(variant.cost_micro_inr)}</Td>
              </tr>
            ))}
          </Table>
          {winner && (
            <div className="mt-4 border-t border-stone-100 pt-4">
              <PromoteWinner
                promptId={report.prompt_id}
                version={winner.prompt_version}
                current={prompt.labels.production}
                label={variantName(winner)}
              />
            </div>
          )}
        </Card>
        {report.variants.length > 0 && (
          <div className="grid gap-6 xl:grid-cols-3">
            <Card title="Accuracy (%) with 95% interval">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                unit="%"
                errorKey="interval"
                series={[{ key: "accuracy", label: "Accuracy", color: "#0f766e" }]}
              />
            </Card>
            <Card title="Latency (ms)">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                series={[
                  { key: "p50", label: "p50", color: "#78716c" },
                  { key: "p95", label: "p95", color: "#d93f1c" },
                ]}
              />
            </Card>
            <Card title="Cost per item (₹)">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                series={[{ key: "cost", label: "₹ per item", color: "#b53015" }]}
              />
            </Card>
          </div>
        )}
        <Card title="Items">
          <div className="space-y-4">
            {items.items.map((item) => (
              <details key={item.item_id} className="rounded-md border border-stone-200 p-3">
                <summary className="cursor-pointer text-sm">
                  <span className="font-mono text-xs text-stone-500">
                    {item.item_id.slice(0, 8)}
                  </span>{" "}
                  {item.tags.map((tag) => (
                    <Badge key={tag}>{tag}</Badge>
                  ))}{" "}
                  {report.variants.map((variant) => {
                    const result = item.results[variant.variant_id];
                    return (
                      <span key={variant.variant_id} className="ml-1" title={variantName(variant)}>
                        {result === undefined
                          ? "·"
                          : result.error
                            ? "⚠"
                            : result.score >= 1
                              ? "✓"
                              : "✗"}
                      </span>
                    );
                  })}
                </summary>
                <div className="mt-3 grid gap-3 lg:grid-cols-2">
                  <div>
                    <div className="text-xs uppercase text-stone-500">Variables</div>
                    <pre className="mt-1 overflow-auto rounded bg-stone-50 p-2 text-xs">
                      {JSON.stringify(item.variables, null, 2)}
                    </pre>
                    <div className="mt-2 text-xs uppercase text-stone-500">Expected</div>
                    <pre className="mt-1 overflow-auto rounded bg-stone-50 p-2 text-xs">
                      {JSON.stringify(item.expected, null, 2)}
                    </pre>
                  </div>
                  <div className="space-y-2">
                    {report.variants.map((variant) => {
                      const result = item.results[variant.variant_id];
                      return (
                        <div key={variant.variant_id} className="rounded bg-stone-50 p-2 text-xs">
                          <div className="mb-1 flex flex-wrap items-center gap-2">
                            <span className="font-medium">{variantName(variant)}</span>
                            {result && (
                              <>
                                <Badge
                                  tone={result.error ? "warn" : result.score >= 1 ? "good" : "bad"}
                                >
                                  {result.error ? "error" : `score ${result.score}`}
                                </Badge>
                                <span>{formatMs(result.latency_ms)}</span>
                                <span>{formatInr(result.cost_micro_inr)}</span>
                                {result.trace_id && (
                                  <TextLink href={`/traces/${result.trace_id}`}>trace</TextLink>
                                )}
                              </>
                            )}
                          </div>
                          <pre className="whitespace-pre-wrap">
                            {result ? (result.error ?? result.output) : "pending"}
                          </pre>
                        </div>
                      );
                    })}
                  </div>
                </div>
              </details>
            ))}
          </div>
          <div className="mt-4 flex justify-end gap-2">
            {after && (
              <Link href={`/evals/${report.id}`} className={secondaryButtonClass}>
                First page
              </Link>
            )}
            {items.next_after && (
              <Link
                href={`/evals/${report.id}?after=${items.next_after}`}
                className={secondaryButtonClass}
              >
                Next →
              </Link>
            )}
          </div>
        </Card>
      </div>
    </>
  );
}
