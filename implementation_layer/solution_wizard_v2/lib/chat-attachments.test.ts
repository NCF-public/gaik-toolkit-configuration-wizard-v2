import { describe, expect, it } from "vitest";
import { CASE_STRINGS } from "./case-strings";
import {
  CHAT_ATTACHMENT_ACCEPT,
  MAX_ATTACHMENT_BYTES,
  MAX_ATTACHMENTS_PER_MESSAGE,
  attachmentRefusalText,
  attachmentSizeProblem,
  attachmentTypeAccepted,
  draftsToRestore,
  parseDrafts,
} from "./chat-attachments";

const fi = CASE_STRINGS.fi;
const labels = {
  sessionFull: "Sessiossa on jo {n} liitettä.",
  sessionBytesFull: "Liitteet voivat viedä enintään {mb} Mt.",
  failed: "Liitettä ei saatu lähetettyä.",
  unreadable: "Tiedostoa ei voitu lukea.",
};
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
    const tooLarge = "Tiedosto on liian suuri. Enimmäiskoko on {mb} Mt.";
    expect(attachmentSizeProblem(MAX_ATTACHMENT_BYTES, tooLarge)).toBeNull();
    expect(attachmentSizeProblem(MAX_ATTACHMENT_BYTES + 1, tooLarge)).toBe(
      "Tiedosto on liian suuri. Enimmäiskoko on 20 Mt.",
    );
  });

  it("brings back the files no message took, as many as a message holds", () => {
    const drafts = parseDrafts({
      files: [{ name: "a.pdf", kind: "pdf", bytes: 3 }, { name: "" }, null, { bytes: 1 }, { name: "b.txt" }],
    });
    expect(drafts).toEqual([
      { name: "a.pdf", bytes: 3 },
      { name: "b.txt", bytes: 0 },
    ]);
    expect(parseDrafts(null)).toEqual([]);
    expect(parseDrafts({ files: "nope" })).toEqual([]);

    // One already in the field is not shown twice.
    expect(draftsToRestore(drafts, new Set(["a.pdf"]), 1)).toEqual([{ name: "b.txt", bytes: 0 }]);
    // A full message takes none.
    expect(draftsToRestore(drafts, new Set(), MAX_ATTACHMENTS_PER_MESSAGE)).toEqual([]);
    const many = Array.from({ length: 9 }, (_, n) => ({ name: `f${n}.txt`, bytes: 1 }));
    expect(draftsToRestore(many, new Set(), 0)).toHaveLength(MAX_ATTACHMENTS_PER_MESSAGE);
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
    expect(
      attachmentRefusalText(422, refusal("input_rejected", "can take 100 MB in all", "attachment_bytes"), fi, labels),
    ).toBe("Liitteet voivat viedä enintään 100 Mt.");
  });

  it("tells a document it could not read from one the malware check refused", () => {
    expect(
      attachmentRefusalText(422, refusal("input_rejected", "the text could not be read", "unreadable"), fi, labels),
    ).toBe(labels.unreadable);
    expect(attachmentRefusalText(422, refusal("input_unsafe", "malware was found"), fi, labels)).not.toBe(
      labels.unreadable,
    );
  });

  it("never shows the api's English words for a refusal it does not name", () => {
    expect(attachmentRefusalText(500, refusal("internal", "Traceback ..."), fi, labels)).toBe(labels.failed);
    expect(attachmentRefusalText(404, null, fi, labels)).toBe(labels.failed);
  });
});
