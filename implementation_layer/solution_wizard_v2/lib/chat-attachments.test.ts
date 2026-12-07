import { describe, expect, it } from "vitest";
import { CASE_STRINGS } from "./case-strings";
import {
  CHAT_ATTACHMENT_ACCEPT,
  MAX_ATTACHMENT_BYTES,
  attachmentRefusalText,
  attachmentSizeProblem,
  attachmentTypeAccepted,
} from "./chat-attachments";

const fi = CASE_STRINGS.fi;
const labels = { sessionFull: "Sessiossa on jo {n} liitettä.", failed: "Liitettä ei saatu lähetettyä." };
const refusal = (error: string, message = "the api's own words", reason?: string) => ({
  detail: { error, message, ...(reason ? { reason } : {}) },
});

describe("chat attachments", () => {
  it("offers only the types the agent can read", () => {
    for (const name of ["Vaatimukset.docx", "lasku.PDF", "kuva.jpeg", "taulukko.xlsx", "muistio.md"]) {
      expect(attachmentTypeAccepted(name), name).toBe(true);
    }
    for (const name of ["puhelu.mp3", "skannaus.tiff", "ohjelma.exe", "arkisto.zip", "docx"]) {
      expect(attachmentTypeAccepted(name), name).toBe(false);
    }
    expect(CHAT_ATTACHMENT_ACCEPT).toContain(".docx");
    expect(CHAT_ATTACHMENT_ACCEPT).not.toContain(".mp3");
  });

  it("refuses a file over the limit before it is sent, naming the limit", () => {
    expect(attachmentSizeProblem(MAX_ATTACHMENT_BYTES, fi)).toBeNull();
    expect(attachmentSizeProblem(MAX_ATTACHMENT_BYTES + 1, fi)).toBe(
      "Tiedosto on liian suuri. Enimmäiskoko on 20 Mt.",
    );
  });

  it("says the api's refusals in the page's language", () => {
    const type = attachmentRefusalText(
      415,
      refusal("input_type_not_accepted", "the file's content does not match its .docx extension"),
      fi,
      labels,
    );
    expect(type).toContain("Tiedoston sisältö ei vastaa sen tiedostopäätettä.");
    expect(type).toContain("Word (DOCX)");
    expect(type).not.toContain("does not match");

    expect(attachmentRefusalText(422, refusal("input_unsafe", "files with macros are not accepted"), fi, labels)).toBe(
      fi.errors.macros,
    );
    expect(attachmentRefusalText(413, refusal("input_too_large", "the file is larger than 20 MB"), fi, labels)).toContain(
      "20 Mt",
    );
    expect(
      attachmentRefusalText(422, refusal("input_rejected", "a session can hold 30", "attachment_limit"), fi, labels),
    ).toBe("Sessiossa on jo 30 liitettä.");
  });

  it("never shows the api's English words for a refusal it does not name", () => {
    expect(attachmentRefusalText(500, refusal("internal", "Traceback ..."), fi, labels)).toBe(labels.failed);
    expect(attachmentRefusalText(404, null, fi, labels)).toBe(labels.failed);
  });
});
