const TEAMS = ["Support", "Payments", "Delivery"];
const MODELS = ["OpenAI", "Anthropic", "Gemini"];
const ROWS = [70, 200, 330];
const CHIP = { width: 136, height: 48 };
const LEFT = 12;
const RIGHT = 640 - 12 - CHIP.width;

const LINES = ROWS.flatMap((y) => [
  { path: `M${LEFT + CHIP.width} ${y} C 210 ${y}, 200 200, 320 200`, dots: "stroke-chart-blue" },
  { path: `M320 200 C 440 200, 430 ${y}, ${RIGHT} ${y}`, dots: "stroke-brand" },
]);

function Chip({ x, y, label, mark }: { x: number; y: number; label: string; mark: string }) {
  return (
    <g transform={`translate(${x} ${y - CHIP.height / 2})`}>
      <rect {...CHIP} rx="10" className="fill-surface stroke-line-strong" />
      <circle cx="22" cy="24" r="5" className={mark} />
      <text x="38" y="29" className="fill-ink text-sm font-medium">
        {label}
      </text>
    </g>
  );
}

function Tomato() {
  return (
    <g>
      <path
        d="M320 134 C 344 112 424 112 428 194 C 431 264 374 292 320 285 C 266 292 209 264 212 194 C 216 112 296 112 320 134 Z"
        className="fill-brand"
      />
      <path
        d="M428 194 C 431 264 374 292 320 285 C 266 292 209 264 212 194 C 226 246 276 264 326 260 C 378 256 416 232 428 194 Z"
        className="fill-brand-shade opacity-25"
      />
      <path
        d="M236 184 C 238 162 250 148 268 143"
        className="fill-none stroke-brand-shine opacity-60"
        strokeWidth="9"
        strokeLinecap="round"
      />
      <path
        d="M320 136 C 302 158 280 162 262 154 C 274 146 280 136 288 130 C 276 128 268 122 262 112 C 282 108 302 112 314 122 C 312 108 316 96 328 88 L 338 94 C 330 102 327 110 328 121 C 340 111 360 108 378 113 C 371 123 363 128 352 130 C 360 137 367 146 378 154 C 360 162 338 157 320 136 Z"
        className="fill-success"
      />
    </g>
  );
}

/** What the product does: every team's calls go through one gateway to any model. */
export function GatewayArt() {
  return (
    <svg
      role="img"
      aria-label="Calls from every team pass through the Tomato gateway to OpenAI, Anthropic and Gemini"
      viewBox="0 0 640 400"
      className="h-auto w-full max-w-2xl"
    >
      <circle cx="320" cy="200" r="150" className="fill-brand-soft" />
      {LINES.map(({ path, dots }) => (
        <g key={path} fill="none" strokeLinecap="round">
          <path d={path} className="stroke-line-strong" strokeWidth="1.5" />
          <path
            d={path}
            pathLength="100"
            strokeWidth="7"
            strokeDasharray="0 25"
            className={`${dots} motion-safe:animate-flow`}
          />
        </g>
      ))}
      <Tomato />
      {ROWS.map((y, index) => (
        <g key={y}>
          <Chip x={LEFT} y={y} label={TEAMS[index]} mark="fill-chart-blue" />
          <Chip x={RIGHT} y={y} label={MODELS[index]} mark="fill-brand" />
        </g>
      ))}
    </svg>
  );
}
