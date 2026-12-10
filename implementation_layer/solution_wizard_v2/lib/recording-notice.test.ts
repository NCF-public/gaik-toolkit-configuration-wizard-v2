import { describe, expect, it } from "vitest";
import {
  FIRST_RECORDING_NOTICE,
  RECORDING_NOTICE_VERSION,
  RECORDING_NOTICE_WITHOUT_TEXT,
  UNKNOWN_NOTICE,
  noticeNamesText,
  noticeVersion,
  offeredNotice,
  standingNoticeSays,
} from "./recording-notice";

describe("noticeVersion", () => {
  it.each([1, 2, 3, 4])("keeps the version %d of a wording there is", (value) => {
    expect(noticeVersion(value)).toBe(value);
  });

  it.each([5, 7])("has no version for %d, later than the wording there is", (value) => {
    expect(value).toBeGreaterThan(RECORDING_NOTICE_VERSION);
    expect(noticeVersion(value)).toBeNull();
  });

  it.each([undefined, null, "2", 0, -1, 1.5, Number.NaN, true, {}])(
    "reads %j as the first wording",
    (value) => {
      expect(noticeVersion(value)).toBe(FIRST_RECORDING_NOTICE);
    },
  );

  it("the wording on the page is never older than the first", () => {
    expect(RECORDING_NOTICE_VERSION).toBeGreaterThanOrEqual(FIRST_RECORDING_NOTICE);
  });
});

describe("standingNoticeSays", () => {
  it("says what a wording it knows says of the text", () => {
    expect(standingNoticeSays(1)).toBe("no_text");
    expect(standingNoticeSays(2)).toBe("text");
    expect(standingNoticeSays(3)).toBe("text");
    expect(standingNoticeSays(4)).toBe("no_text");
  });

  it.each([5, 7, UNKNOWN_NOTICE])("claims nothing of a wording it does not know (%j)", (notice) => {
    expect(standingNoticeSays(notice)).toBe("unknown");
  });

  it.each([undefined, null, "2", {}])("takes a value that names no wording (%j) as the first", (notice) => {
    expect(standingNoticeSays(notice)).toBe("no_text");
  });

  it("knows the wording on the page", () => {
    expect(standingNoticeSays(RECORDING_NOTICE_VERSION)).toBe("text");
  });
});

describe("noticeNamesText", () => {
  it("says of each wording whether it says the text is stored", () => {
    expect(noticeNamesText(1)).toBe(false);
    expect(noticeNamesText(2)).toBe(true);
    expect(noticeNamesText(3)).toBe(true);
    expect(noticeNamesText(4)).toBe(false);
  });

  it.each([0, 5, 7])("a wording nobody knows (%d) names nothing", (version) => {
    expect(noticeNamesText(version)).toBe(false);
  });

  it("the wording on the page is one whose meaning is listed", () => {
    expect(noticeNamesText(RECORDING_NOTICE_VERSION)).toBe(true);
  });
});

describe("offeredNotice", () => {
  it("asks with the wording that names the text only where the API offers it", () => {
    expect(offeredNotice(RECORDING_NOTICE_VERSION)).toBe(RECORDING_NOTICE_VERSION);
    expect(noticeNamesText(offeredNotice(RECORDING_NOTICE_VERSION))).toBe(true);
  });

  it("asks with the wording that says the text is not stored where the API offers that", () => {
    expect(offeredNotice(RECORDING_NOTICE_WITHOUT_TEXT)).toBe(RECORDING_NOTICE_WITHOUT_TEXT);
    expect(noticeNamesText(offeredNotice(RECORDING_NOTICE_WITHOUT_TEXT))).toBe(false);
  });

  it.each([1, 2, undefined, null, "3", 5, 1.5])(
    "asks with the first wording for %s, which says the text is not stored",
    (value) => {
      expect(offeredNotice(value)).toBe(FIRST_RECORDING_NOTICE);
      expect(noticeNamesText(offeredNotice(value))).toBe(false);
    },
  );
});
