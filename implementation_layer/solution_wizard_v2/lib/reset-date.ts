import { fillTemplate } from "@/lib/chat-template";
import type { TierStrings } from "@/lib/tier-strings";

const TAG = { fi: "fi-FI", en: "en-GB" };

/** A weekday's name; 1 is Monday, as wizard_api counts. */
export function weekdayName(day: number, locale: "fi" | "en"): string {
  // 1 January 2024 was a Monday.
  return new Intl.DateTimeFormat(TAG[locale], { weekday: "long", timeZone: "UTC" }).format(
    new Date(Date.UTC(2024, 0, day)),
  );
}

/** When usage starts again from zero: `day` is wizard_api's UTC date, or null for never. */
export function resetText(day: string | null, mine: TierStrings["mine"], locale: "fi" | "en"): string {
  if (day === null) return mine.resetsNever;
  const date = new Intl.DateTimeFormat(TAG[locale], {
    day: "numeric",
    month: locale === "fi" ? "numeric" : "long",
    year: "numeric",
    timeZone: "UTC",
  }).format(new Date(`${day}T00:00:00Z`));
  return fillTemplate(mine.resetsOn, { date });
}
