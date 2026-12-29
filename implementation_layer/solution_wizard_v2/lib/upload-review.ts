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
  personalData: {
    warning:
      "Tiedostossa näyttää olevan henkilötietoja: {found}. Poista tiedosto, ellei niitä tarvita. Nimiä, osoitteita ja kuvien sisältöä ei tunnisteta.",
    kinds: {
      identity_code: "henkilötunnuksia",
      bank_account: "tilinumeroita",
      payment_card: "maksukortin numeroita",
      phone: "puhelinnumeroita",
      email: "sähköpostiosoitteita",
    },
  },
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
  status: {
    title: "Tarkistettavaksi lähettämäsi tiedostot",
    waiting: "odottaa ylläpitäjän tarkistusta",
    allowed: "hyväksytty: voit lisätä saman tiedoston uudelleen",
    upheld: "hylkäys pysyy voimassa",
    lost: "tiedosto on kadonnut, eikä sitä ehditty tarkistaa: lähetä se uudelleen",
  },
  admin: {
    tab: "Hylätyt tiedostot",
    intro:
      "Sisältötarkistus hylkäsi nämä tiedostot, ja käyttäjä pyysi tarkistusta. Hyväksy tiedosto, jos hylkäys oli virhe: käyttäjä voi silloin lisätä juuri tämän tiedoston. Tiedosto poistetaan, kun päätät, ja viimeistään {days} päivän kuluttua.",
    none: "Yksikään tiedosto ei odota tarkistusta.",
    warning: "Tiedoston sisältö voi olla järkyttävää. Jos epäilet laitonta sisältöä, älä avaa, kopioi tai lähetä sitä eteenpäin, vaan toimi organisaation ohjeen mukaan.",
    asked: "Pyydetty {time}",
    unknownUser: "Tuntematon käyttäjä",
    severity: "{category}, taso {level}",
    categories: {
      Hate: "Viha",
      Sexual: "Seksuaalinen sisältö",
      Violence: "Väkivalta",
      SelfHarm: "Itsensä vahingoittaminen",
      too_large: "Liian suuri tarkistettavaksi",
      uncheckable: "Ei voitu tarkistaa",
    } as Record<string, string>,
    note: "Käyttäjän viesti",
    download: "Lataa tiedosto",
    gone: "Tiedostoa ei enää säilytetä. Käyttäjä voi lähettää sen uudelleen.",
    allow: "Hyväksy tiedosto",
    uphold: "Pidä hylättynä",
    deciding: "Tallennetaan…",
    decided: "Tiedostosta on jo päätetty.",
    failed: "Päätöstä ei voitu tallentaa. Yritä uudelleen.",
  },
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
  personalData: {
    warning:
      "The file seems to contain personal data: {found}. Remove the file unless it is needed. Names, addresses and what images show are not detected.",
    kinds: {
      identity_code: "personal identity codes",
      bank_account: "bank account numbers",
      payment_card: "payment card numbers",
      phone: "phone numbers",
      email: "email addresses",
    },
  },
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
  status: {
    title: "Files you sent for review",
    waiting: "waiting for an admin's review",
    allowed: "allowed: you can add the same file again",
    upheld: "stays refused",
    lost: "the file was lost before it was reviewed: send it again",
  },
  admin: {
    tab: "Refused files",
    intro:
      "The content check refused these files and their users asked for a review. Allow a file if it was refused by mistake: its user can then add this exact file. The file is removed when you decide, and after {days} days at the latest.",
    none: "No file is waiting for a review.",
    warning: "A file's content can be distressing. If you suspect illegal content, do not open, copy or forward it; follow your organisation's procedure.",
    asked: "Asked {time}",
    unknownUser: "Unknown user",
    severity: "{category}, level {level}",
    categories: {
      Hate: "Hate",
      Sexual: "Sexual content",
      Violence: "Violence",
      SelfHarm: "Self-harm",
      too_large: "Too large to check",
      uncheckable: "Could not be checked",
    },
    note: "The user's note",
    download: "Download the file",
    gone: "The file is no longer kept. The user can send it again.",
    allow: "Allow the file",
    uphold: "Keep it refused",
    deciding: "Saving…",
    decided: "This file has already been decided.",
    failed: "The decision could not be saved. Please try again.",
  },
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

/** What became of a refused upload its user sent for review (GET .../upload-refusals). */
export type UploadReview = {
  reference: string;
  kind: string;
  asked_at: string;
  decision: "allowed" | "upheld" | null;
  /** Whether the api still has the file; a decided one's is removed. */
  file_kept?: boolean;
};

/** The refused files a review can still be asked for: not those it was asked for already. */
export function notYetReviewed(refused: RefusedUpload[], reviews: UploadReview[]): RefusedUpload[] {
  const asked = new Set(reviews.map((r) => r.reference));
  return refused.filter((r) => !asked.has(r.reference));
}

/** Which line a review gets: one that waits with no file left has to be sent again. */
export function reviewState(review: UploadReview): "waiting" | "allowed" | "upheld" | "lost" {
  return review.decision ?? (review.file_kept === false ? "lost" : "waiting");
}

/** How long an answer is shown: as long as the api keeps the file at most. */
const SHOWN_MS = 14 * 24 * 60 * 60 * 1000;

/** The reviews still worth showing; an old answer is not repeated for ever. */
export function reviewsToShow(reviews: UploadReview[], now: number): UploadReview[] {
  return reviews.filter((r) => now - Date.parse(r.asked_at) < SHOWN_MS);
}

const REFERENCE_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function isReference(value: unknown): value is string {
  return typeof value === "string" && REFERENCE_RE.test(value);
}

/** The reference of a content check refusal in an error answer, or null. */
export function refusalReference(body: unknown): string | null {
  const detail = (body as { detail?: unknown } | null)?.detail;
  if (!detail || typeof detail !== "object") return null;
  const { error, reference } = detail as { error?: unknown; reference?: unknown };
  return error === "content_refused" && isReference(reference) ? reference : null;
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
