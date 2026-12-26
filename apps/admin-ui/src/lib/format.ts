const MICRO = 1_000_000;
const grouping = new Intl.NumberFormat("en-IN");

/** Exact rupees from integer micro-INR: never rounds a small cost down to ₹0.00. */
export function formatInr(microInr: number): string {
  const sign = microInr < 0 ? "-" : "";
  const absolute = Math.abs(Math.trunc(microInr));
  const whole = Math.floor(absolute / MICRO);
  const fraction = String(absolute % MICRO)
    .padStart(6, "0")
    .replace(/0+$/, "")
    .padEnd(2, "0");
  return `${sign}₹${grouping.format(whole)}.${fraction}`;
}

export function formatCount(value: number): string {
  return grouping.format(value);
}

export function formatPercent(rate: number | null | undefined, digits = 1): string {
  return rate == null ? "—" : `${(rate * 100).toFixed(digits)}%`;
}

export function formatMs(value: number | null | undefined): string {
  return value == null ? "—" : `${grouping.format(Math.round(value))} ms`;
}

const dateTime = new Intl.DateTimeFormat("en-IN", {
  dateStyle: "medium",
  timeStyle: "medium",
  timeZone: "Asia/Kolkata",
});

export function formatTime(iso: string | null | undefined): string {
  return iso ? `${dateTime.format(new Date(iso))} IST` : "—";
}

export function rupeesToMicro(rupees: string): number | null {
  const match = /^(\d{1,9})(?:\.(\d{1,6}))?$/.exec(rupees.trim());
  if (!match) {
    return null;
  }
  return Number(match[1]) * MICRO + Number((match[2] ?? "").padEnd(6, "0"));
}
