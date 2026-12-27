"use client";

import dynamic from "next/dynamic";

// Recharts is the largest dependency; it loads only on pages that draw a chart.
const loading = () => <div className="h-60 animate-pulse rounded-sm bg-muted" />;

export const LineSeriesChart = dynamic(() => import("./charts").then((m) => m.LineSeriesChart), {
  ssr: false,
  loading,
});
export const BarSeriesChart = dynamic(() => import("./charts").then((m) => m.BarSeriesChart), {
  ssr: false,
  loading,
});
