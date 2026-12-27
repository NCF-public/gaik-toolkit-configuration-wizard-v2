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

/** What was found in the files of the PoC tab, by name; `seen` once the user started a run with it. */
export type WarnedInputs = Record<string, { found: PersonalDataFound; seen: boolean }>;

/** After an upload: a file with a finding is new to the user, a clean one of the same name is not warned of. */
export function warnedAfterUpload(warned: WarnedInputs, name: string, found: PersonalDataFound | null): WarnedInputs {
  const rest = Object.fromEntries(Object.entries(warned).filter(([n]) => n !== name));
  return found ? { ...rest, [name]: { found, seen: false } } : rest;
}

/** The files the automatic run waits for: warned of, still there, and no run started by the user since. */
export function unseenWarned(warned: WarnedInputs, files: readonly { name: string }[]): string[] {
  return files.map((f) => f.name).filter((n) => Object.hasOwn(warned, n) && !warned[n].seen);
}

/** The user started a run: every file there then was their choice. */
export function warnedSeen(warned: WarnedInputs): WarnedInputs {
  return Object.fromEntries(Object.entries(warned).map(([n, w]) => [n, { ...w, seen: true }]));
}

/** What the browser tab kept over a reload; anything that is not it reads as nothing. */
export function storedWarned(stored: string | null): WarnedInputs {
  try {
    const parsed: unknown = JSON.parse(stored ?? "{}");
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return {};
    return Object.fromEntries(
      Object.entries(parsed).flatMap(([name, value]) => {
        const found = personalDataFound({ personal_data: value });
        return found ? [[name, { found, seen: (value as { seen?: unknown }).seen === true }]] : [];
      }),
    );
  } catch {
    return {};
  }
}
