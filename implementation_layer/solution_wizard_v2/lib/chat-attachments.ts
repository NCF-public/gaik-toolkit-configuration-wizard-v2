/**
 * Files attached to a chat message (wizard_api `chat_attachments`).
 *
 * The api keeps them in the session's own folder, apart from the package, and
 * tells the agent of the ones a message names. These are its limits, said
 * here so the chat can refuse a file before it is sent, and the words for a
 * refusal in the page's language.
 */

import type { CaseStrings } from "@/lib/case-strings";
import { caseErrorText, type AcceptedInput } from "@/lib/case-error";
import { personalDataFound, type PersonalDataFound } from "@/lib/personal-data";
import { isReference } from "@/lib/upload-review";

/** wizard_api `chat_attachments.MAX_BYTES`, `MAX_PER_MESSAGE`, `MAX_FILES`, `MAX_TOTAL_BYTES`. */
export const MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024;
export const MAX_ATTACHMENTS_PER_MESSAGE = 5;
export const MAX_ATTACHMENTS_PER_SESSION = 30;
export const MAX_ATTACHMENT_TOTAL_BYTES = 100 * 1024 * 1024;

/** The types the agent can read (wizard_api `chat_attachments.KINDS`). */
export const CHAT_ATTACHMENT_TYPES: AcceptedInput[] = [
  { kind: "pdf", label: "PDF", extensions: [".pdf"] },
  { kind: "docx", label: "Word (DOCX)", extensions: [".docx"] },
  { kind: "xlsx", label: "Excel (XLSX)", extensions: [".xlsx"] },
  { kind: "png", label: "PNG", extensions: [".png"] },
  { kind: "jpeg", label: "JPEG", extensions: [".jpg", ".jpeg"] },
  { kind: "gif", label: "GIF", extensions: [".gif"] },
  { kind: "webp", label: "WebP", extensions: [".webp"] },
  { kind: "txt", label: "TXT", extensions: [".txt"] },
  { kind: "md", label: "MD", extensions: [".md", ".markdown"] },
  { kind: "csv", label: "CSV", extensions: [".csv"] },
  { kind: "json", label: "JSON", extensions: [".json"] },
];

/** The file picker's `accept`. */
export const CHAT_ATTACHMENT_ACCEPT = CHAT_ATTACHMENT_TYPES.flatMap((t) => t.extensions).join(",");

export type ChatAttachLabels = {
  /** The paperclip button. */
  attach: string;
  /** "Poista liite": the chip's remove button, followed by the file's name. */
  remove: string;
  /** Read out while a file is on its way. */
  uploading: string;
  /** What is sent when the user attached files and wrote nothing. */
  onlyFiles: string;
  /** Shown once under the chips: what not to attach. */
  reminder: string;
  /** "Viestiin voi liittää enintään {n} tiedostoa." */
  perMessage: string;
  /** "Sessiossa on jo {n} liitettä. Poista ..." */
  sessionFull: string;
  /** The session's attachments would take more than {mb} MB in all. */
  sessionBytesFull: string;
  /** The message named a file the session no longer holds. */
  missing: string;
  /** The upload failed for a reason the api did not name. */
  failed: string;
  /** "Tiedosto on liian suuri. Enimmäiskoko on {mb} Mt." */
  tooLarge: string;
  /** The file's text could not be read (a broken or odd document); not the malware check. */
  unreadable: string;
  /** Taking a file off the message did not reach the session; the chip is back. */
  removeFailed: string;
};

/** Null when the file may be sent; else why not, from `tooLarge` ("... {mb} Mt."). */
export function attachmentSizeProblem(size: number, tooLarge: string): string | null {
  if (size <= MAX_ATTACHMENT_BYTES) return null;
  return tooLarge.replace("{mb}", String(MAX_ATTACHMENT_BYTES / (1024 * 1024)));
}

/** What became of one upload (`postAttachment`). */
export type UploadOutcome =
  | {
      /** The name the session keeps the file under. */
      name: string;
      /** What the api found in it that looks like personal data. */
      personalData: PersonalDataFound | null;
    }
  | {
      /** Why it was refused: the route's own words, else the caller's. */
      error: string;
      /** A content check refusal's: a review can be asked for by it. */
      reference?: string;
    };

/**
 * How long an upload may take before it counts as failed: the api's checks of
 * the file (a malware scan of up to a minute and a content check of a minute
 * and a half), and `bytes` over a line of 1 Mbit/s. Files sent together share
 * the line, so each gets the time of them all (`bytesTogether`).
 */
export const uploadTimeoutMs = (bytes: number) => 180_000 + Math.ceil(bytes / 125);

/** The bytes that leave when these files are sent at once: one that is too large stays. */
export const bytesTogether = (files: { size: number }[]) =>
  files.reduce((sum, { size }) => sum + (size > MAX_ATTACHMENT_BYTES ? 0 : size), 0);

/**
 * Uploads one file to the session's attachments. `failed`: the words for a
 * failure the route did not explain, an upload that stalled included.
 * `together`: the bytes of all the files sent at once with it.
 */
export async function postAttachment(
  sessionId: string,
  file: File,
  failed: string,
  together: number,
): Promise<UploadOutcome> {
  const form = new FormData();
  form.append("file", file, file.name);
  try {
    const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/attachments`, {
      method: "POST",
      body: form,
      signal: AbortSignal.timeout(uploadTimeoutMs(together)),
    });
    const body = (await res.json().catch(() => null)) as {
      name?: unknown;
      message?: unknown;
      reference?: unknown;
    } | null;
    if (res.ok && typeof body?.name === "string") return { name: body.name, personalData: personalDataFound(body) };
    return {
      error: typeof body?.message === "string" ? body.message : failed,
      ...(isReference(body?.reference) ? { reference: body.reference } : {}),
    };
  } catch {
    return { error: failed };
  }
}

/** A file the session holds that no message took yet (GET .../attachments). */
export type DraftAttachment = { name: string; bytes: number; personal_data?: { found: PersonalDataFound } };

/** The files of a drafts listing; anything malformed is left out. */
export function parseDrafts(body: unknown): DraftAttachment[] {
  const files = (body as { files?: unknown } | null)?.files;
  if (!Array.isArray(files)) return [];
  return files.flatMap((f) => {
    const { name, bytes } = (f ?? {}) as { name?: unknown; bytes?: unknown };
    if (typeof name !== "string" || !name) return [];
    const found = personalDataFound(f);
    return [{ name, bytes: typeof bytes === "number" ? bytes : 0, ...(found ? { personal_data: { found } } : {}) }];
  });
}

/**
 * The drafts to show beside the chips already in the field: those not shown
 * yet, as many as the message has room for (`held` counts the chips that are
 * not refused ones).
 */
export function draftsToRestore(drafts: DraftAttachment[], shown: Set<string>, held: number): DraftAttachment[] {
  const room = Math.max(0, MAX_ATTACHMENTS_PER_MESSAGE - held);
  return drafts.filter((d) => !shown.has(d.name)).slice(0, room);
}

/** Whether the file's name is one of the types the agent can read. */
export function attachmentTypeAccepted(name: string): boolean {
  const lower = name.toLowerCase();
  return CHAT_ATTACHMENT_TYPES.some((t) => t.extensions.some((ext) => lower.endsWith(ext)));
}

/**
 * Why the api refused an attachment, in the page's language: the refusals a
 * file meets as a case input are worded as they are there; the size and the
 * session's limit are the chat's own.
 */
export function attachmentRefusalText(
  status: number,
  body: unknown,
  s: CaseStrings,
  labels: Pick<ChatAttachLabels, "sessionFull" | "sessionBytesFull" | "failed" | "unreadable">,
): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  const fields = detail && typeof detail === "object" ? (detail as { error?: unknown; reason?: unknown }) : {};
  if (status === 413 || fields.error === "input_too_large") {
    return s.errors.tooLarge.replace("{mb}", String(MAX_ATTACHMENT_BYTES / (1024 * 1024)));
  }
  if (fields.reason === "attachment_limit") {
    return labels.sessionFull.replace("{n}", String(MAX_ATTACHMENTS_PER_SESSION));
  }
  if (fields.reason === "attachment_bytes") {
    return labels.sessionBytesFull.replace("{mb}", String(MAX_ATTACHMENT_TOTAL_BYTES / (1024 * 1024)));
  }
  if (fields.error === "input_rejected" && fields.reason === "unreadable") return labels.unreadable;
  if (
    fields.error === "input_type_not_accepted" ||
    fields.error === "input_unsafe" ||
    fields.error === "scanner_unavailable" ||
    fields.error === "content_refused" ||
    fields.error === "content_check_unavailable" ||
    fields.error === "upload_rate_limited"
  ) {
    return caseErrorText(status, body, s, labels.failed, CHAT_ATTACHMENT_TYPES);
  }
  return labels.failed;
}
