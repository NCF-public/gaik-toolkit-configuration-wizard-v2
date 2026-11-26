/**
 * Uploads the api's content check refused, and a person's review of one.
 *
 * When the check is on (`content_check` in wizard_api's /health), the places
 * that take files say so in one line. A refusal answers with a reference; the
 * person can send the same file back with a note, and a person reviews it
 * (wizard_api `upload_refusals`). Nothing here calls a file "safe": the check
 * is automatic and can be wrong, and the words say only that.
 */

import type { Locale } from "@/lib/i18n";

export const APPEAL_NOTE_MAX_CHARS = 1000;

const fi = {
  checkNote:
    "Kuvat ja asiakirjat tarkistetaan automaattisesti haitallisen sisällön varalta. Automaattinen tarkistus voi erehtyä. Jos tiedosto hylätään, voit pyytää, että ihminen tarkistaa sen.",
  refused: "Tiedosto hylättiin automaattisessa tarkistuksessa.",
  reference: "Viite",
  askReview: "Pyydä ihmistä tarkistamaan",
  intro:
    "Jos tiedosto on mielestäsi asiallinen, liitä sama tiedosto uudelleen ja kerro halutessasi lyhyesti, mitä se sisältää. Tiedosto säilytetään tarkistajaa varten enintään 14 päivää.",
  noteLabel: "Viesti tarkistajalle (vapaaehtoinen)",
  fileLabel: "Sama tiedosto uudelleen",
  attached: "Liitteenä: {name}",
  send: "Lähetä tarkistettavaksi",
  sending: "Lähetetään…",
  cancel: "Peruuta",
  sent: "Kiitos, pyyntö on vastaanotettu. Ihminen tarkistaa tiedoston. Jos se hyväksytään, voit lisätä sen myöhemmin uudelleen.",
  errors: {
    exists: "Tämän tiedoston tarkistusta on jo pyydetty.",
    rateLimited: "Olet lähettänyt tänään jo enimmäismäärän tarkistuspyyntöjä. Yritä uudelleen huomenna.",
    fileDiffers: "Liitä sama tiedosto, joka hylättiin.",
    reviewFull: "Tarkistukseen ei voi juuri nyt lähettää tiedostoja. Hylkäys on tallessa; lähetä pyyntö myöhemmin uudelleen.",
    tooLarge: "Tiedosto on liian suuri.",
    noFile: "Liitä hylätty tiedosto.",
    failed: "Pyyntöä ei voitu lähettää. Yritä hetken kuluttua uudelleen.",
  },
};

export type UploadReviewStrings = typeof fi;

const en: UploadReviewStrings = {
  checkNote:
    "Images and documents are checked automatically for harmful content. The automatic check can be wrong. If a file is refused, you can ask a person to review it.",
  refused: "The file was refused by the automatic check.",
  reference: "Reference",
  askReview: "Ask a person to review it",
  intro:
    "If you think the file is appropriate, attach the same file again and, if you like, say briefly what it contains. The file is kept for the reviewer for at most 14 days.",
  noteLabel: "Note for the reviewer (optional)",
  fileLabel: "The same file again",
  attached: "Attached: {name}",
  send: "Send for review",
  sending: "Sending…",
  cancel: "Cancel",
  sent: "Thank you, your request was received. A person will review the file. If it is allowed, you can add it again later.",
  errors: {
    exists: "A review of this file has already been asked for.",
    rateLimited: "You have sent the most review requests allowed today. Please try again tomorrow.",
    fileDiffers: "Attach the same file that was refused.",
    reviewFull: "Review cannot take files right now. The refusal is kept; send the request again later.",
    tooLarge: "The file is too large.",
    noFile: "Attach the refused file.",
    failed: "The request could not be sent. Please try again in a moment.",
  },
};

export const UPLOAD_REVIEW_STRINGS: Record<Locale, UploadReviewStrings> = { fi, en };

/** A refused upload the person may ask a review of; `file` while the page still holds it. */
export type RefusedUpload = { reference: string; name: string; file?: File };

const REFERENCE_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function isReference(value: unknown): value is string {
  return typeof value === "string" && REFERENCE_RE.test(value);
}

/** The reference of a content check refusal in an error answer, or null. */
export function refusalReference(body: unknown): string | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (!detail || typeof detail !== "object") return null;
  const { error, reference } = detail as { error?: unknown; reference?: unknown };
  return error === "input_unsafe" && isReference(reference) ? reference : null;
}

/** What the form says when the api did not take the request. */
export function appealErrorText(status: number, body: unknown, s: UploadReviewStrings): string {
  const detail = (body as { detail?: unknown } | null)?.detail;
  const code = detail && typeof detail === "object" ? String((detail as { error?: unknown }).error ?? "") : "";
  if (code === "appeal_exists" || status === 409) return s.errors.exists;
  if (code === "appeal_rate_limited" || status === 429) return s.errors.rateLimited;
  if (code === "appeal_file_differs") return s.errors.fileDiffers;
  if (code === "review_full") return s.errors.reviewFull;
  if (code === "input_too_large" || status === 413) return s.errors.tooLarge;
  return s.errors.failed;
}
