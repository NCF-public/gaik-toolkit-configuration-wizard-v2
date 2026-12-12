// The agent prices its work in US dollars; users see euros, at the deployment's
// fixed rate (WIZARD_USD_EUR_RATE) or at the one the default caps were set with.

const DEFAULT_RATE = 1 / 1.08;

export function usdToEur(usd: number, rate: number | null): number {
  return usd * (rate ?? DEFAULT_RATE);
}

/**
 * Euros typed by a person, as dollars. `bound` is the most allowed, in dollars:
 * the euros shown for it are rounded, and typing them back must not go a cent over.
 */
export function eurToUsd(eur: number, rate: number | null, bound: number | null = null): number {
  const usd = Math.round((eur / (rate ?? DEFAULT_RATE)) * 10000) / 10000;
  return bound !== null && usd > bound && usd - bound < 0.02 ? bound : usd;
}

/** "12,50 €" / "€12.50"; a whole amount has no cents. */
export function formatEur(eur: number, locale: "fi" | "en"): string {
  const rounded = Math.round(eur * 100) / 100;
  return new Intl.NumberFormat(locale === "fi" ? "fi-FI" : "en-GB", {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: Number.isInteger(rounded) ? 0 : 2,
    maximumFractionDigits: 2,
  }).format(rounded);
}

/** A number typed in a form: a comma is a decimal point. Null when it is not a number above zero. */
export function parseAmount(raw: string): number | null {
  const text = raw.trim().replace(/\s/g, "").replace(",", ".");
  const value = /^\d+(\.\d+)?$/.test(text) ? Number(text) : NaN;
  return Number.isFinite(value) && value > 0 ? value : null;
}

/** An amount as a form shows it, to be typed over: at most two decimals. */
export function amountInput(value: number | null, locale: "fi" | "en"): string {
  if (value === null) return "";
  const text = String(Math.round(value * 100) / 100);
  return locale === "fi" ? text.replace(".", ",") : text;
}
