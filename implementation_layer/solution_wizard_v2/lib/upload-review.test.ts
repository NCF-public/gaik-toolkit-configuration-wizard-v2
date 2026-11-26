import { describe, expect, it } from "vitest";
import { UPLOAD_REVIEW_STRINGS, appealErrorText, isReference, refusalReference } from "@/lib/upload-review";

const REF = "3f1c2a4e-5b6d-4e7f-8a9b-0c1d2e3f4a5b";
const refusal = (error: string, extra: Record<string, unknown> = {}) => ({
  detail: { error, message: "m", trace_id: "trace-0001", ...extra },
});

describe("a content check refusal's reference", () => {
  it("is read from an input_unsafe answer, and only as a UUID", () => {
    expect(refusalReference(refusal("input_unsafe", { reference: REF }))).toBe(REF);
    expect(refusalReference(refusal("input_unsafe"))).toBeNull();
    expect(refusalReference(refusal("input_unsafe", { reference: "../x" }))).toBeNull();
    expect(refusalReference(refusal("input_rejected", { reference: REF }))).toBeNull();
    expect(refusalReference(null)).toBeNull();
    expect(isReference(REF)).toBe(true);
    expect(isReference(REF.toUpperCase())).toBe(false);
  });
});

describe("what the review form says when the request is not taken", () => {
  const fi = UPLOAD_REVIEW_STRINGS.fi;
  it.each([
    [409, refusal("appeal_exists"), fi.errors.exists],
    [429, refusal("appeal_rate_limited"), fi.errors.rateLimited],
    [422, refusal("appeal_file_differs"), fi.errors.fileDiffers],
    [413, refusal("input_too_large"), fi.errors.tooLarge],
    [503, refusal("review_full"), fi.errors.reviewFull],
    [502, {}, fi.errors.failed],
  ])("a %i says it in the page's language", (status, body, expected) => {
    expect(appealErrorText(status, body, fi)).toBe(expected);
  });
});

describe("the words", () => {
  it("say the check is automatic and can be wrong, and never call a file safe", () => {
    for (const s of Object.values(UPLOAD_REVIEW_STRINGS)) {
      const all = JSON.stringify(s).toLowerCase();
      expect(all).not.toMatch(/turvallinen|\bsafe\b/);
    }
    expect(UPLOAD_REVIEW_STRINGS.fi.checkNote).toContain("automaattisesti");
    expect(UPLOAD_REVIEW_STRINGS.fi.checkNote).toContain("voi erehtyä");
    expect(UPLOAD_REVIEW_STRINGS.en.checkNote).toContain("can be wrong");
  });

  it("have the same keys in both languages", () => {
    const keys = (o: object): string[] =>
      Object.entries(o).flatMap(([k, v]) => (typeof v === "object" ? keys(v).map((x) => `${k}.${x}`) : [k]));
    expect(keys(UPLOAD_REVIEW_STRINGS.en)).toEqual(keys(UPLOAD_REVIEW_STRINGS.fi));
  });
});
