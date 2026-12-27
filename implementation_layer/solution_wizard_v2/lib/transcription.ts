import type { TranscriptionStrings } from "@/lib/transcription-strings";

export type TranscriptionService = {
  id: string;
  /** null: the deployment's cloud model. */
  name: string | null;
  processed: "own" | "external";
  languages: string[];
  /** Why this solution cannot use it, or null. */
  reason: string | null;
};

/** What wizard_api says of a session's transcription (services/transcription.py). */
export type TranscriptionView = {
  transcribes: boolean;
  services: TranscriptionService[];
  chosen: string | null;
  choice_gone?: boolean;
  language: string | null;
  text_may_leave?: boolean;
  /** A recording in a folder of the test material, which the tab does not list. */
  recording_in_folder?: boolean;
};

/** Inputs that hold no sound, as wizard_api counts them; any other may be a recording. */
const NO_SOUND = new Set(
  "pdf docx xlsx csv txt md json xml html yaml yml png jpg jpeg gif webp tif tiff".split(" "),
);

/** Whether a test run on these files has to wait for a service. */
export const transcriptionBlocks = (view: TranscriptionView | null, files: string[]): boolean =>
  view !== null &&
  view.transcribes &&
  view.chosen === null &&
  (view.recording_in_folder === true ||
    files.some((name) => !NO_SOUND.has(name.split(".").pop()?.toLowerCase() ?? "")));

/**
 * What the PoC tab says under the services, the most important first: where the
 * recording goes, what that leaves out, and when to turn to the administrator.
 */
export function transcriptionNotes(
  view: TranscriptionView,
  s: TranscriptionStrings,
): Array<{ tone: "warning" | "info"; text: string }> {
  const usable = view.services.filter((x) => x.reason === null);
  const packageFirst = view.services.some((x) => x.processed === "own" && x.reason === "package");
  if (usable.length === 0) return [{ tone: "warning", text: packageFirst ? s.packageFirst : s.notSetUp }];
  const chosen = usable.find((x) => x.id === view.chosen);
  if (!chosen) return [{ tone: "warning", text: view.choice_gone ? s.chooseAgain : s.choose }];

  const notes: Array<{ tone: "warning" | "info"; text: string }> = [];
  if (chosen.processed === "external") notes.push({ tone: "warning", text: s.external });
  else {
    notes.push({ tone: "info", text: s.own });
    if (view.text_may_leave) notes.push({ tone: "info", text: s.textLater });
  }
  if (packageFirst) notes.push({ tone: "info", text: s.packageFirst });
  else if (usable.every((x) => x.processed === "external")) notes.push({ tone: "info", text: s.onlyExternal });
  else if (usable.length === 1) notes.push({ tone: "info", text: s.onlyOne });
  return notes;
}

/** "suomi, englanti" for ["fi", "en"], in the page's language. */
export function languageNames(codes: string[], locale: string): string {
  const names = new Intl.DisplayNames([locale], { type: "language" });
  return codes.map((code) => names.of(code) ?? code).join(", ");
}

/** The codes typed on the admin's page, or null when one is not a code. */
export function parseLanguages(typed: string): string[] | null {
  const codes = typed
    .split(/[\s,;]+/)
    .filter(Boolean)
    .map((code) => code.toLowerCase());
  return codes.every((code) => /^[a-z]{2}$/.test(code)) ? [...new Set(codes)] : null;
}
