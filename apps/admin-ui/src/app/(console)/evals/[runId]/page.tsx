import { Activity, Layers, ListChecks, Target } from "lucide-react";
import { notFound } from "next/navigation";

import { BarSeriesChart } from "@/components/lazy-charts";
import { RunStatus } from "@/components/run-status";
import {
  Badge,
  Card,
  CodeBlock,
  Columns,
  Mono,
  PageHeader,
  Pager,
  Stack,
  StatCard,
  Table,
  Td,
  TextLink,
  Well,
} from "@/components/ui";
import { ApiError, controlPlane } from "@/lib/api";
import { formatInr, formatMs, formatPercent, formatTime } from "@/lib/format";
import { uuidOrUndefined } from "@/lib/params";
import type {
  EvalItem,
  EvalReport,
  EvalResult,
  ItemPage,
  PromptDetail,
  Variant,
} from "@/lib/types";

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

function scoreMark(result: EvalResult | undefined): string {
  if (result === undefined) {
    return "·";
  }
  if (result.error) {
    return "⚠";
  }
  return result.score >= 1 ? "✓" : "✗";
}

function ItemRow({ item, variants }: { item: EvalItem; variants: Variant[] }) {
  return (
    <details>
      <summary className="cursor-pointer px-4 py-3 hover:bg-canvas">
        <span className="ml-1 inline-flex flex-wrap items-center gap-2 align-middle">
          <Mono>{item.item_id.slice(0, 8)}</Mono>
          {item.tags.map((tag) => (
            <Badge key={tag}>{tag}</Badge>
          ))}
          {variants.map((variant) => (
            <span key={variant.variant_id} title={variantName(variant)}>
              {scoreMark(item.results[variant.variant_id])}
            </span>
          ))}
        </span>
      </summary>
      <div className="grid gap-2 px-4 pb-4 lg:grid-cols-2">
        <div className="space-y-2">
          <Well label="Variables">
            <CodeBlock>{JSON.stringify(item.variables, null, 2)}</CodeBlock>
          </Well>
          <Well label="Expected">
            <CodeBlock>{JSON.stringify(item.expected, null, 2)}</CodeBlock>
          </Well>
        </div>
        <div className="space-y-2">
          {variants.map((variant) => {
            const result = item.results[variant.variant_id];
            return (
              <Well
                key={variant.variant_id}
                label={
                  <span className="flex flex-wrap items-center gap-2">
                    {variantName(variant)}
                    {result && (
                      <>
                        <Badge
                          tone={result.error ? "warning" : result.score >= 1 ? "success" : "danger"}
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
                  </span>
                }
              >
                <CodeBlock>{result ? (result.error ?? result.output) : "pending"}</CodeBlock>
              </Well>
            );
          })}
        </div>
      </div>
    </details>
  );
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
      <Stack>
        <Columns count={4}>
          <StatCard
            label="Status"
            icon={Activity}
            tone="green"
            value={<RunStatus status={report.status} />}
            hint={
              report.finished_at
                ? `finished ${formatTime(report.finished_at)}`
                : "updates by itself"
            }
          />
          <StatCard
            label="Progress"
            icon={ListChecks}
            tone="blue"
            value={formatPercent(progress, 0)}
            hint={`${report.completed_results} of ${report.expected_results} results`}
          />
          <StatCard
            label="Variants"
            icon={Layers}
            tone="purple"
            value={report.variants.length}
            hint="prompt version × model"
          />
          <StatCard
            label="Scorer"
            icon={Target}
            tone="orange"
            value={<span className="text-base">{String(report.scorer.type)}</span>}
          />
        </Columns>
        <Card title="Comparison">
          <Stack>
            {winner && (
              <PromoteWinner
                promptId={report.prompt_id}
                version={winner.prompt_version}
                current={prompt.labels.production}
                label={variantName(winner)}
              />
            )}
            <Table
              head={[
                "Variant",
                { label: "Accuracy", numeric: true },
                { label: "95% interval", numeric: true },
                { label: "Passed", numeric: true },
                { label: "Errors", numeric: true },
                { label: "p50", numeric: true },
                { label: "p95", numeric: true },
                { label: "Cost / item", numeric: true },
                { label: "Total cost", numeric: true },
              ]}
            >
              {report.variants.map((variant) => (
                <tr key={variant.variant_id}>
                  <Td look="strong">
                    <span className="inline-flex items-center gap-2">
                      {variantName(variant)}
                      {variant === winner && <Badge tone="success">best</Badge>}
                    </span>
                  </Td>
                  <Td numeric>{formatPercent(variant.accuracy)}</Td>
                  <Td numeric look="muted">
                    {formatPercent(variant.accuracy_low)} – {formatPercent(variant.accuracy_high)}
                  </Td>
                  <Td numeric>
                    {variant.passes} / {variant.results}
                  </Td>
                  <Td numeric>{variant.errors}</Td>
                  <Td numeric>{formatMs(variant.p50_latency_ms)}</Td>
                  <Td numeric>{formatMs(variant.p95_latency_ms)}</Td>
                  <Td numeric>
                    {variant.cost_per_item_micro_inr === null
                      ? "—"
                      : formatInr(variant.cost_per_item_micro_inr)}
                  </Td>
                  <Td numeric>{formatInr(variant.cost_micro_inr)}</Td>
                </tr>
              ))}
            </Table>
          </Stack>
        </Card>
        {report.variants.length > 0 && (
          <Columns count={3}>
            <Card title="Accuracy (%) with 95% interval">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                unit="%"
                errorKey="interval"
                series={[{ key: "accuracy", label: "Accuracy", color: "blue" }]}
              />
            </Card>
            <Card title="Latency (ms)">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                series={[
                  { key: "p50", label: "p50", color: "blue" },
                  { key: "p95", label: "p95", color: "orange" },
                ]}
              />
            </Card>
            <Card title="Cost per item (₹)">
              <BarSeriesChart
                rows={chartRows}
                x="variant"
                series={[{ key: "cost", label: "₹ per item", color: "orange" }]}
              />
            </Card>
          </Columns>
        )}
        <Card title="Items">
          <div className="-mx-4 divide-y divide-line border-y border-line">
            {items.items.map((item) => (
              <ItemRow key={item.item_id} item={item} variants={report.variants} />
            ))}
          </div>
          <Pager
            shown={items.items.length}
            first={after ? { href: `/evals/${report.id}`, label: "First page" } : undefined}
            next={
              items.next_after
                ? { href: `/evals/${report.id}?after=${items.next_after}`, label: "Next →" }
                : undefined
            }
          />
        </Card>
      </Stack>
    </>
  );
}
