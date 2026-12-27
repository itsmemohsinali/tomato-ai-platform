"use client";

import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  ErrorBar,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

const COLORS = {
  orange: "var(--color-chart-orange)",
  blue: "var(--color-chart-blue)",
  red: "var(--color-chart-red)",
};

export type Series = { key: string; label: string; color: keyof typeof COLORS };
export type Row = Record<string, string | number | number[] | null>;

const HEIGHT = 240;
const MARGIN = { top: 8, right: 8, bottom: 0, left: 0 };
const TICK = { fontSize: 12, fill: "var(--color-ink-muted)" };
const X_AXIS = { tick: TICK, tickLine: false, axisLine: false };
const Y_AXIS = { ...X_AXIS, width: 64 };
const GRID = <CartesianGrid stroke="var(--color-line)" vertical={false} />;

function tooltip(series: Series[], unit = "") {
  return (
    <Tooltip
      isAnimationActive={false}
      cursor={{ stroke: "var(--color-line-strong)", fill: "var(--color-muted)" }}
      content={({ active, payload, label }) =>
        active && payload?.length ? (
          <div className="rounded-sm border border-line bg-surface px-3 py-2 text-xs shadow-menu">
            <div className="mb-1 text-ink-muted">{label}</div>
            {series.map((item) => {
              const value = payload.find((entry) => entry.dataKey === item.key)?.value;
              return (
                <div key={item.key} className="flex items-center gap-2">
                  <span
                    aria-hidden
                    className="h-0.5 w-3"
                    style={{ background: COLORS[item.color] }}
                  />
                  <span className="font-medium">
                    {String(value ?? "—")}
                    {unit}
                  </span>
                  <span className="text-ink-muted">{item.label}</span>
                </div>
              );
            })}
          </div>
        ) : null
      }
    />
  );
}

/** One series is named by the card's title, so only two or more get a legend. */
function legend(series: Series[]) {
  return series.length > 1 ? (
    <Legend
      iconSize={10}
      itemSorter={null}
      formatter={(name: ReactNode) => <span className="text-xs text-ink">{name}</span>}
    />
  ) : null;
}

export function LineSeriesChart({
  rows,
  x,
  series,
  unit,
}: {
  rows: Row[];
  x: string;
  series: Series[];
  unit?: string;
}) {
  return (
    <ResponsiveContainer width="100%" height={HEIGHT}>
      <LineChart data={rows} margin={MARGIN}>
        {GRID}
        <XAxis dataKey={x} {...X_AXIS} minTickGap={24} />
        <YAxis {...Y_AXIS} unit={unit} />
        {tooltip(series, unit)}
        {legend(series)}
        {series.map((item) => (
          <Line
            key={item.key}
            type="monotone"
            dataKey={item.key}
            name={item.label}
            stroke={COLORS[item.color]}
            strokeWidth={2}
            dot={false}
            isAnimationActive={false}
          />
        ))}
      </LineChart>
    </ResponsiveContainer>
  );
}

export function BarSeriesChart({
  rows,
  x,
  series,
  unit,
  errorKey,
}: {
  rows: Row[];
  x: string;
  series: Series[];
  unit?: string;
  // Per-row [below, above] distances for an error bar on the first series (e.g. a 95% interval).
  errorKey?: string;
}) {
  return (
    <ResponsiveContainer width="100%" height={HEIGHT}>
      <BarChart data={rows} margin={MARGIN} barGap={2}>
        {GRID}
        <XAxis dataKey={x} {...X_AXIS} interval="equidistantPreserveStart" />
        <YAxis {...Y_AXIS} unit={unit} />
        {tooltip(series, unit)}
        {legend(series)}
        {series.map((item, index) => (
          <Bar
            key={item.key}
            dataKey={item.key}
            name={item.label}
            fill={COLORS[item.color]}
            radius={[4, 4, 0, 0]}
            maxBarSize={24}
            isAnimationActive={false}
          >
            {errorKey && index === 0 && (
              <ErrorBar
                dataKey={errorKey}
                width={6}
                stroke="var(--color-ink)"
                isAnimationActive={false}
              />
            )}
          </Bar>
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}
