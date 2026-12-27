const COLUMNS = 16;
const ROWS = 7;
const STEP = 6;
const RADIUS = 2;

const FILLS = {
  orange: "fill-chart-orange",
  blue: "fill-chart-blue",
  purple: "fill-chart-purple",
  green: "fill-chart-green",
  red: "fill-chart-red",
};

export type DotTone = keyof typeof FILLS;

/** At most `COLUMNS` averages in time order; a short series is padded on the left. */
function toColumns(values: number[]): number[] {
  if (values.length <= COLUMNS) {
    return [...Array<number>(COLUMNS - values.length).fill(0), ...values];
  }
  return Array.from({ length: COLUMNS }, (_, index) => {
    const slice = values.slice(
      Math.floor((index * values.length) / COLUMNS),
      Math.floor(((index + 1) * values.length) / COLUMNS),
    );
    return slice.reduce((sum, value) => sum + value, 0) / slice.length;
  });
}

/**
 * The house dot grid: shows the shape of a trend, not exact values, so it is decorative.
 * `max` is the value of a full column; without it, that is the highest value shown.
 */
export function DotChart({ values, tone, max }: { values: number[]; tone: DotTone; max?: number }) {
  const columns = toColumns(values);
  const highest = max ?? Math.max(...columns);
  return (
    <svg
      aria-hidden
      viewBox={`0 0 ${COLUMNS * STEP} ${ROWS * STEP}`}
      className="h-[42px] w-24 shrink-0"
    >
      {columns.map((value, column) => {
        const filled = value > 0 ? Math.max(1, Math.round((value / highest) * ROWS)) : 0;
        return Array.from({ length: ROWS }, (_, row) => (
          <circle
            key={`${column}-${row}`}
            cx={column * STEP + STEP / 2}
            cy={(ROWS - row) * STEP - STEP / 2}
            r={RADIUS}
            className={row < filled ? FILLS[tone] : "fill-chart-empty"}
          />
        ));
      })}
    </svg>
  );
}
