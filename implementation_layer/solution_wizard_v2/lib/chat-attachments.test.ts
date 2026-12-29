import { afterEach, describe, expect, it, vi } from "vitest";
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
  bytesTogether,
  postAttachment,
  uploadTimeoutMs,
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

describe("the upload of one file", () => {
  const file = new File(["not a real document"], "lasku.pdf");
  const reference = "1b4e28ba-2fa1-41d2-883f-0016d3cca427";
  const answer = (status: number, body: unknown) =>
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify(body), { status }));
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("gives the name the session keeps the file under, and what was found in it", async () => {
    answer(201, { name: "lasku-2.pdf", bytes: 19, personal_data: { found: { email: 2 } } });
    expect(await postAttachment("s1", file, "failed", file.size)).toEqual({ name: "lasku-2.pdf", personalData: { email: 2 } });
    answer(201, { name: "lasku.pdf", bytes: 19 });
    expect(await postAttachment("s1", file, "failed", file.size)).toEqual({ name: "lasku.pdf", personalData: null });
  });

  it("gives the route's own words for a refusal, with the reference a review is asked by", async () => {
    answer(422, { message: "Tiedosto hylättiin.", reference });
    expect(await postAttachment("s1", file, "failed", file.size)).toEqual({ error: "Tiedosto hylättiin.", reference });
    answer(415, { message: "Tyyppiä ei tueta.", reference: "not a reference" });
    expect(await postAttachment("s1", file, "failed", file.size)).toEqual({ error: "Tyyppiä ei tueta." });
    answer(500, null);
    expect(await postAttachment("s1", file, "failed", file.size)).toEqual({ error: "failed" });
  });

  it("ends one that stalls as failed, after a time that grows with the files sent at once with it", async () => {
    const limit = new AbortController();
    const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValue(limit.signal);
    vi.stubGlobal(
      "fetch",
      (_url: string, init: RequestInit) =>
        new Promise((_resolve, reject) => init.signal?.addEventListener("abort", () => reject(new Error("aborted")))),
    );

    const outcome = postAttachment("s1", file, "failed", MAX_ATTACHMENT_BYTES);
    limit.abort();
    expect(await outcome).toEqual({ error: "failed" });
    expect(timeout).toHaveBeenCalledWith(uploadTimeoutMs(MAX_ATTACHMENT_BYTES));
    expect(uploadTimeoutMs(MAX_ATTACHMENT_BYTES)).toBeGreaterThan(uploadTimeoutMs(file.size));
  });

  it("counts the files that are sent, not one that is too large", () => {
    expect(bytesTogether([{ size: 300 }, { size: MAX_ATTACHMENT_BYTES + 1 }, { size: MAX_ATTACHMENT_BYTES }])).toBe(
      MAX_ATTACHMENT_BYTES + 300,
    );
    expect(bytesTogether([])).toBe(0);
  });
});
