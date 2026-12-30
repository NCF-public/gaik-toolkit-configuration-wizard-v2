import { describe, expect, it } from "vitest";
import { LOCALES, dictionary } from "./i18n";
import {
  FIRST_RECORDING_NOTICE,
  RECORDING_NOTICE_VERSION,
  RECORDING_NOTICE_WITHOUT_TEXT,
  RECORDING_NOTICE_WITH_FILES,
  RECORDING_NOTICE_WITH_FULL_THINKING,
  RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES,
  RECORDING_NOTICE_WITH_THINKING,
  RECORDING_NOTICE_WITH_THINKING_AND_FILES,
  UNKNOWN_NOTICE,
  askedNotice,
  noticeNamesFiles,
  noticeNamesFullThinking,
  noticeNamesText,
  noticeNamesThinking,
  noticeVersion,
  offeredNotice,
  standingNoticeSays,
} from "./recording-notice";

describe("noticeVersion", () => {
  it.each([1, 2, 3, 4, 5, 6, 7, 8, 9])("keeps the version %d of a wording there is", (value) => {
    expect(noticeVersion(value)).toBe(value);
  });

  it.each([10, 11])("has no version for %d, later than the wording there is", (value) => {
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
    expect(standingNoticeSays(5)).toBe("thinking");
    expect(standingNoticeSays(6)).toBe("files");
    expect(standingNoticeSays(7)).toBe("thinking_files");
    expect(standingNoticeSays(8)).toBe("full_thinking");
    expect(standingNoticeSays(9)).toBe("full_thinking_files");
  });

  it.each([10, 11, UNKNOWN_NOTICE])("claims nothing of a wording it does not know (%j)", (notice) => {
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
    expect(noticeNamesText(5)).toBe(true);
    expect(noticeNamesText(6)).toBe(true);
    expect(noticeNamesText(7)).toBe(true);
    expect(noticeNamesText(8)).toBe(true);
    expect(noticeNamesText(9)).toBe(true);
  });

  it.each([0, 10, 11])("a wording nobody knows (%d) names nothing", (version) => {
    expect(noticeNamesText(version)).toBe(false);
  });

  it("the wording on the page is one whose meaning is listed", () => {
    expect(noticeNamesText(RECORDING_NOTICE_VERSION)).toBe(true);
  });
});

describe("noticeNamesThinking", () => {
  it.each([1, 2, 3, 4, 6, 10])("is no for version %d, which does not name the reasoning", (version) => {
    expect(noticeNamesThinking(version)).toBe(false);
  });

  it.each([5, 7, 8, 9])("is yes for version %d, which names it", (version) => {
    expect(noticeNamesThinking(version)).toBe(true);
    expect(noticeNamesFullThinking(version)).toBe(version >= 8);
  });
});

describe("noticeNamesFiles", () => {
  it.each([1, 2, 3, 4, 5, 8, 10])("is no for version %d, which does not name the files", (version) => {
    expect(noticeNamesFiles(version)).toBe(false);
  });

  it.each([6, 7, 9])("is yes for version %d, which names them", (version) => {
    expect(noticeNamesFiles(version)).toBe(true);
  });
});

describe("offeredNotice", () => {
  it("asks with the wording that names the model's reasoning where the API offers it", () => {
    expect(offeredNotice(5)).toBe(RECORDING_NOTICE_WITH_THINKING);
    expect(noticeNamesText(offeredNotice(5))).toBe(true);
    expect(offeredNotice(8)).toBe(RECORDING_NOTICE_WITH_FULL_THINKING);
  });

  it.each([
    RECORDING_NOTICE_WITH_FILES,
    RECORDING_NOTICE_WITH_THINKING_AND_FILES,
    RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES,
  ])(
    "asks with the wording that names the files where the API offers it (%d)",
    (version) => {
      expect(offeredNotice(version)).toBe(version);
    },
  );

  it("asks with the wording that names the text only where the API offers it", () => {
    expect(offeredNotice(RECORDING_NOTICE_VERSION)).toBe(RECORDING_NOTICE_VERSION);
    expect(noticeNamesText(offeredNotice(RECORDING_NOTICE_VERSION))).toBe(true);
  });

  it("asks with the wording that says the text is not stored where the API offers that", () => {
    expect(offeredNotice(RECORDING_NOTICE_WITHOUT_TEXT)).toBe(RECORDING_NOTICE_WITHOUT_TEXT);
    expect(noticeNamesText(offeredNotice(RECORDING_NOTICE_WITHOUT_TEXT))).toBe(false);
  });

  it.each([1, 2, undefined, null, "3", 10, 1.5])(
    "asks with the first wording for %s, which says the text is not stored",
    (value) => {
      expect(offeredNotice(value)).toBe(FIRST_RECORDING_NOTICE);
      expect(noticeNamesText(offeredNotice(value))).toBe(false);
    },
  );
});

describe("askedNotice", () => {
  // What each version promises, looked up in the wording itself: a change to the
  // wordings or to their choice that breaks the pair fails here.
  const SAYS = {
    fi: {
      stored: "viestiesi ja wizardin vastausten teksti",
      notStored: "vastausten tekstiä ei tallenneta",
      thinking: "tekoälymallin tiivistelmät omasta päättelystään, joissa voi olla tietoja viesteistäsi ja tiedostoistasi",
      fullThinking: "tekoälymallin päättely kokonaan tai tiivistelmänä, jossa voi olla tietoja viesteistäsi ja tiedostoistasi",
      files: ["session tiedostojen nimet ja niiden sisältö", "lataamasi tekstitiedostot", "PoC:n vastaukset", "tarkastajan päätökset ja kommentit", "henkilötietoja"],
    },
    en: {
      stored: "the text of your messages",
      notStored: "replies is not stored",
      thinking: "the AI model's summaries of its own reasoning, which can repeat things from your messages and files",
      fullThinking: "the AI model's reasoning, in full or as a summary, which can repeat things from your messages and files",
      files: ["the names of the session's files and their content", "text files you upload", "the PoC's answers", "a reviewer's decisions and comments", "personal data"],
    },
  } as const;

  describe.each(LOCALES)("in %s", (locale) => {
    const wordings = dictionary(locale).recordingChoice;
    const says = SAYS[locale];

    it("version 3 says the text is stored and names no reasoning", () => {
      const asked = askedNotice(wordings, RECORDING_NOTICE_VERSION);
      expect(asked.noticeVersion).toBe(3);
      expect(asked.title).toBe(wordings.title);
      expect(asked.body).toContain(says.stored);
      expect(asked.body).not.toContain(says.notStored);
      expect(asked.body).not.toContain(says.thinking);
    });

    it("version 5 names the reasoning", () => {
      const asked = askedNotice(wordings, RECORDING_NOTICE_WITH_THINKING);
      expect(asked.noticeVersion).toBe(5);
      expect(asked.title).toBe(wordings.title);
      expect(asked.body).toContain(says.thinking);
      expect(asked.body).not.toContain(says.notStored);
    });

    it.each([
      [RECORDING_NOTICE_WITH_FILES, false],
      [RECORDING_NOTICE_WITH_THINKING_AND_FILES, true],
    ])("version %d names each kind of file, and the reasoning only where it is stored (%s)", (offered, thinking) => {
      const asked = askedNotice(wordings, offered);
      expect(asked.noticeVersion).toBe(offered);
      expect(asked.title).toBe(wordings.titleWithFiles);
      expect(asked.body).toContain(says.stored);
      for (const part of says.files) expect(asked.body).toContain(part);
      expect(asked.body.includes(says.thinking)).toBe(thinking);
      expect(asked.body).not.toContain(says.notStored);
    });

    it.each([
      [RECORDING_NOTICE_WITH_FULL_THINKING, 5],
      [RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES, 7],
    ])("version %d says what version %d says, and that the reasoning itself is stored", (offered, earlier) => {
      const asked = askedNotice(wordings, offered);
      expect(asked.noticeVersion).toBe(offered);
      expect(asked.title).toBe(askedNotice(wordings, earlier).title);
      expect(asked.body).toBe(askedNotice(wordings, earlier).body.replace(says.thinking, says.fullThinking));
      expect(asked.body).toContain(says.fullThinking);
    });

    it.each([
      RECORDING_NOTICE_VERSION,
      RECORDING_NOTICE_WITH_THINKING,
      RECORDING_NOTICE_WITH_FULL_THINKING,
      RECORDING_NOTICE_WITHOUT_TEXT,
      1,
    ])(
      "version %d does not say the content of files is stored",
      (offered) => {
        const asked = askedNotice(wordings, offered);
        expect(asked.title).not.toBe(wordings.titleWithFiles);
        expect(asked.body).not.toContain(says.files[0]);
      },
    );

    it.each([
      [RECORDING_NOTICE_WITHOUT_TEXT, 4],
      [FIRST_RECORDING_NOTICE, 1],
      [undefined, 1],
      [10, 1],
    ])("offered %j, it says the text is not stored and answers version %d", (offered, version) => {
      const asked = askedNotice(wordings, offered);
      expect(asked.noticeVersion).toBe(version);
      expect(asked.title).toBe(wordings.titleWithoutText);
      expect(asked.body).toContain(says.notStored);
      expect(asked.body).not.toContain(says.thinking);
    });
  });
});
