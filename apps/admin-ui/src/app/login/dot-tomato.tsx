const COLUMNS = 45;
const ROWS = 25;
const STEP = 12;
const RADIUS = 4;
const CENTER = 22;

function isLeaf(dx: number, row: number): boolean {
  const reach = Math.abs(dx);
  switch (row) {
    case 2:
    case 3:
      return reach === 0;
    case 4:
      return reach <= 1;
    case 5:
      return reach <= 6;
    case 6:
      return reach <= 4 || reach === 7;
    case 7:
      return reach <= 1 || reach === 4 || reach === 5;
    case 8:
      return reach === 0 || reach === 5;
    default:
      return false;
  }
}

function isInEllipse(x: number, y: number, radiusX: number, radiusY: number): boolean {
  return (x / radiusX) ** 2 + (y / radiusY) ** 2 <= 1;
}

function fillOf(column: number, row: number): string {
  const dx = column - CENTER;
  if (isLeaf(dx, row)) {
    return "fill-chart-green";
  }
  if (isInEllipse(dx, row - 14, 11.4, 9.3)) {
    return isInEllipse(dx + 5, row - 11, 2.4, 1.6) ? "fill-chart-yellow" : "fill-brand";
  }
  return "fill-chart-empty";
}

/** The product's tomato, drawn on the same dot grid as the dashboard's small charts. */
export function DotTomato() {
  return (
    <svg
      aria-hidden
      viewBox={`0 0 ${COLUMNS * STEP} ${ROWS * STEP}`}
      className="h-auto w-full max-w-2xl"
    >
      {Array.from({ length: COLUMNS * ROWS }, (_, index) => {
        const column = index % COLUMNS;
        const row = Math.floor(index / COLUMNS);
        return (
          <circle
            key={index}
            cx={column * STEP + STEP / 2}
            cy={row * STEP + STEP / 2}
            r={RADIUS}
            className={fillOf(column, row)}
          />
        );
      })}
    </svg>
  );
}
