"use client";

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

export type Series = { key: string; label: string; color: string };
export type Row = Record<string, string | number | number[] | null>;

const AXIS = { fontSize: 12, fill: "#78716c" };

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
    <ResponsiveContainer width="100%" height={260}>
      <LineChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#e7e5e4" vertical={false} />
        <XAxis dataKey={x} tick={AXIS} tickLine={false} axisLine={false} minTickGap={24} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} unit={unit} width={64} />
        <Tooltip />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {series.map((item) => (
          <Line
            key={item.key}
            type="monotone"
            dataKey={item.key}
            name={item.label}
            stroke={item.color}
            strokeWidth={2}
            dot={false}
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
    <ResponsiveContainer width="100%" height={260}>
      <BarChart data={rows} margin={{ top: 8, right: 16, bottom: 0, left: 0 }}>
        <CartesianGrid stroke="#e7e5e4" vertical={false} />
        <XAxis dataKey={x} tick={AXIS} tickLine={false} axisLine={false} interval={0} />
        <YAxis tick={AXIS} tickLine={false} axisLine={false} unit={unit} width={64} />
        <Tooltip />
        <Legend wrapperStyle={{ fontSize: 12 }} />
        {series.map((item, index) => (
          <Bar
            key={item.key}
            dataKey={item.key}
            name={item.label}
            fill={item.color}
            radius={[3, 3, 0, 0]}
          >
            {errorKey && index === 0 && <ErrorBar dataKey={errorKey} width={6} stroke="#44403c" />}
          </Bar>
        ))}
      </BarChart>
    </ResponsiveContainer>
  );
}
