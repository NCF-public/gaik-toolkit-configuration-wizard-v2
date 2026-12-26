/**
 * What wizard_api said of an uploaded file's personal data (`personal_data` in the
 * answers of the three upload routes, services/personal_data.py). It is advice shown
 * under the file: the user takes the file off or goes on. The api reads the file
 * itself, and only counts come here, never what was found.
 */

/** The kinds in the order they are named. */
export const PERSONAL_DATA_KINDS = ["identity_code", "bank_account", "payment_card", "phone", "email"] as const;
export type PersonalDataKind = (typeof PERSONAL_DATA_KINDS)[number];
export type PersonalDataFound = Partial<Record<PersonalDataKind, number>>;

export type PersonalDataStrings = {
  /** "{found}" is the list of kinds with their counts. */
  warning: string;
  kinds: Record<PersonalDataKind, string>;
};

/** The counts in an upload's answer; null when nothing was found or said. */
export function personalDataFound(body: unknown): PersonalDataFound | null {
  const found = (body as { personal_data?: { found?: unknown } } | null)?.personal_data?.found;
  if (!found || typeof found !== "object") return null;
  const counts: PersonalDataFound = {};
  for (const kind of PERSONAL_DATA_KINDS) {
    const count = (found as Record<string, unknown>)[kind];
    if (typeof count === "number" && Number.isInteger(count) && count > 0) counts[kind] = count;
  }
  return Object.keys(counts).length ? counts : null;
}

/** The warning's line for one file. */
export function personalDataWarning(name: string, found: PersonalDataFound, s: PersonalDataStrings): string {
  const parts = PERSONAL_DATA_KINDS.filter((kind) => found[kind]).map((kind) => `${s.kinds[kind]} (${found[kind]})`);
  // Functions, so that a "$&" in the file's name is written as it is.
  return `${name}: ${s.warning.replace("{found}", () => parts.join(", "))}`;
}
