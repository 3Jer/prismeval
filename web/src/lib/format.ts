import type { DecimalValue } from "../types/api";

const missing = "—";
const decimal = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i;

export function toNumber(value: DecimalValue | null | undefined): number | null {
  if (typeof value === "string" && !decimal.test(value.trim())) return null;
  if (value == null) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function formatPercent(rate: number | null | undefined, digits = 1): string {
  const value = toNumber(rate);
  return value === null ? missing : `${(value * 100).toFixed(digits)}%`;
}

const usd = new Intl.NumberFormat("en-US", {
  style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 6,
});
const count = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });

export function formatCostUsd(value: DecimalValue | null | undefined): string {
  const amount = toNumber(value);
  return amount === null ? missing : usd.format(amount);
}

export function formatDurationMs(ms: number | null | undefined): string {
  const value = toNumber(ms);
  if (value === null) return missing;
  return Math.abs(value) < 1000 ? `${count.format(value)} ms` : `${(value / 1000).toFixed(2)} s`;
}

export function formatTokens(n: number): string {
  if (!Number.isFinite(n)) return missing;
  if (n >= 1e9) return `${Number((n / 1e9).toFixed(1))}b`;
  if (n >= 1e6) return `${Number((n / 1e6).toFixed(1))}m`;
  if (n >= 1e3) return `${Number((n / 1e3).toFixed(1))}k`;
  return String(n);
}

export type DeltaKind = "percent" | "cost" | "duration" | "number";

const deltaFormat: Record<DeltaKind, (value: number) => string> = {
  percent: (value) => `${(value * 100).toFixed(1)} pp`,
  cost: formatCostUsd,
  duration: formatDurationMs,
  number: (value) => count.format(value),
};

export function formatSignedDelta(delta: number | null | undefined, kind: DeltaKind): string {
  const value = toNumber(delta);
  if (value === null) return missing;
  const sign = value === 0 ? "" : value > 0 ? "+" : "−";
  return sign + deltaFormat[kind](Math.abs(value));
}

export function classifyDeltaPolarity(
  delta: number | null | undefined,
  higherIsBetter: boolean,
): "good" | "bad" | "neutral" {
  const value = toNumber(delta);
  if (value === null || value === 0) return "neutral";
  return (value > 0) === higherIsBetter ? "good" : "bad";
}
