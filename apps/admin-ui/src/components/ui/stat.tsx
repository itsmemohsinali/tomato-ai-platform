import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";

import { DotChart, type DotTone } from "./dot-chart";

const ICON_BOXES: Record<DotTone, string> = {
  orange: "bg-chart-orange/10 text-chart-orange",
  blue: "bg-chart-blue/10 text-chart-blue",
  purple: "bg-chart-purple/10 text-chart-purple",
  green: "bg-success-soft text-success",
  red: "bg-chart-red/10 text-chart-red",
};

/** One headline number in its own card, with the shape of its trend when there is one. */
export function StatCard({
  label,
  value,
  hint,
  icon: Icon,
  tone,
  trend,
  trendMax,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode;
  icon: LucideIcon;
  tone: DotTone;
  trend?: number[];
  trendMax?: number;
}) {
  return (
    <div className="flex flex-col justify-between gap-3 rounded-md border border-line bg-surface p-4 shadow-card">
      <div className="flex items-center gap-2">
        <span
          aria-hidden
          className={`grid size-6 shrink-0 place-items-center rounded-sm ${ICON_BOXES[tone]}`}
        >
          <Icon className="size-4" strokeWidth={1.5} />
        </span>
        <span className="font-medium">{label}</span>
      </div>
      <div className="flex items-end justify-between gap-3">
        <div className="min-w-0">
          <div className="text-figure font-medium break-words">{value}</div>
          {hint && <div className="text-xs text-ink-muted">{hint}</div>}
        </div>
        {trend && <DotChart values={trend} tone={tone} max={trendMax} />}
      </div>
    </div>
  );
}

/** A number inside a card that already has a title. */
export function Metric({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="min-w-0">
      <div className="text-xs text-ink-muted">{label}</div>
      <div className="text-base font-medium break-words">{value}</div>
      {hint && <div className="text-xs text-ink-muted">{hint}</div>}
    </div>
  );
}
