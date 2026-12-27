import { describe, expect, it } from "vitest";
import {
  personalDataFound,
  personalDataWarning,
  storedWarned,
  unseenWarned,
  warnedAfterUpload,
  warnedSeen,
} from "./personal-data";
import { parseDrafts } from "./chat-attachments";
import { UPLOAD_REVIEW_STRINGS } from "./upload-review";

describe("personal data in an uploaded file", () => {
  it("takes the counts of the known kinds only", () => {
    const body = { personal_data: { checked: true, found: { email: 2, phone: 0, identity_code: 1, name: 4, bank_account: "3" } } };
    expect(personalDataFound(body)).toEqual({ identity_code: 1, email: 2 });
  });

  it.each([null, {}, { personal_data: null }, { personal_data: { found: {} } }, { personal_data: { found: { email: -1 } } }])(
    "says nothing for %j",
    (body) => expect(personalDataFound(body)).toBeNull(),
  );

  it("survives the listing's two readings, the route's and the page's", () => {
    const file = { name: "a.csv", bytes: 1, personal_data: { checked: true, found: { email: 2 } } };
    const [draft] = parseDrafts({ files: parseDrafts({ files: [file] }) });
    expect(personalDataFound(draft)).toEqual({ email: 2 });
  });

  it("names the file and what was found, in both languages", () => {
    const found = { email: 2, identity_code: 1 };
    const fi = personalDataWarning("a$&.csv", found, UPLOAD_REVIEW_STRINGS.fi.personalData);
    expect(fi).toMatch(/^a\$&\.csv: .*henkilötunnuksia \(1\), sähköpostiosoitteita \(2\)/);
    expect(personalDataWarning("a.csv", found, UPLOAD_REVIEW_STRINGS.en.personalData)).toContain(
      "personal identity codes (1), email addresses (2)",
    );
  });
});

describe("the files the automatic test run waits for", () => {
  const found = { email: 2 };

  it("holds a file with a finding until it is taken off or the user starts a run", () => {
    const warned = warnedAfterUpload({}, "a.csv", found);
    expect(unseenWarned(warned, [{ name: "a.csv" }, { name: "b.csv" }])).toEqual(["a.csv"]);
    expect(unseenWarned(warned, [{ name: "b.csv" }])).toEqual([]);
    expect(unseenWarned(warnedSeen(warned), [{ name: "a.csv" }])).toEqual([]);
    // Added again after the run: new to the user. A clean one of the same name is not.
    expect(unseenWarned(warnedAfterUpload(warnedSeen(warned), "a.csv", found), [{ name: "a.csv" }])).toEqual(["a.csv"]);
    expect(warnedAfterUpload(warned, "a.csv", null)).toEqual({});
  });

  it("is the same after a reload, and nothing when the stored value is something else", () => {
    const warned = warnedSeen(warnedAfterUpload({}, "a.csv", found));
    expect(storedWarned(JSON.stringify(warned))).toEqual(warned);
    for (const stored of [null, "", "x", "[]", "null", '{"a.csv":1}']) expect(storedWarned(stored)).toEqual({});
  });
});
