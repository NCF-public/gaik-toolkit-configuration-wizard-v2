// Which wording of the recording question a user answered.
//
// The question says what is stored when the user allows it. When that changes,
// the wording gets a new version, and the answer carries the version of the
// wording that was on the page: wizard_api keeps it with the answer and stores
// only what that wording named. Version 1 said the text of messages and replies
// is not stored; version 2 says it is stored when the user allows storing.
// Version 3 says the same of the text, and adds that audit records are kept
// with either answer. Version 4 says the text is not stored, and the same of
// the audit records. Version 5 says what version 3 does, and that summaries of
// the AI model's reasoning are stored with the text. Versions 6 and 7 say what 3
// and 5 do, and that the content of the session's files is stored too. Versions 8 and 9
// say what 5 and 7 do, and that the reasoning is stored, not only summaries: some
// models send no summary of it.

/** The first wording, and what an answer that names no version was given to. */
export const FIRST_RECORDING_NOTICE = 1;

/** The wording in lib/i18n.ts (`recordingChoice`) now, where message text is stored.
 * Give it a new version with the wording. */
export const RECORDING_NOTICE_VERSION = 3;

/** The wording now where message text is not stored (`titleWithoutText`, `bodyWithoutText`). */
export const RECORDING_NOTICE_WITHOUT_TEXT = 4;

/** The wording now where the model's reasoning is stored too (`bodyWithThinking`). */
export const RECORDING_NOTICE_WITH_THINKING = 5;

/** The wording now where the content of the session's files is stored too (`bodyWithFiles`). */
export const RECORDING_NOTICE_WITH_FILES = 6;

/** The wording now where both the reasoning and the files are (`bodyWithThinkingAndFiles`). */
export const RECORDING_NOTICE_WITH_THINKING_AND_FILES = 7;

/** The wording now where the reasoning may be stored in full (`bodyWithFullThinking`). */
export const RECORDING_NOTICE_WITH_FULL_THINKING = 8;

/** The wording now where that and the files are (`bodyWithFullThinkingAndFiles`). */
export const RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES = 9;

/** The newest wording there is; an answer cannot name a later one. */
const LATEST_NOTICE = 9;

/**
 * The version to ask with, from the `aiops_notice_offered` wizard_api gives: the
 * wording that says message text is stored only where the API stores it
 * (WIZARD_AIOPS_RECORD_TEXT), and the ones that add the model's reasoning and the
 * files' content only where those are stored (WIZARD_AIOPS_RECORD_THINKING,
 * WIZARD_AIOPS_RECORD_FILE_CONTENT). Anything else, a wording this app does not know
 * or an API older than the field included, is the first version: the page then
 * says the text is not stored, and the answer allows nothing more than that.
 */
export function offeredNotice(value: unknown): number {
  return value === RECORDING_NOTICE_VERSION ||
    value === RECORDING_NOTICE_WITHOUT_TEXT ||
    value === RECORDING_NOTICE_WITH_THINKING ||
    value === RECORDING_NOTICE_WITH_FILES ||
    value === RECORDING_NOTICE_WITH_THINKING_AND_FILES ||
    value === RECORDING_NOTICE_WITH_FULL_THINKING ||
    value === RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES
    ? value
    : FIRST_RECORDING_NOTICE;
}

/** Whether the wording of that version says the text of messages and replies is stored. */
export function noticeNamesText(version: number): boolean {
  return NAMES_TEXT[version] ?? false;
}

/** Whether the wording of that version says the model's reasoning is stored, as a summary or in full. */
export function noticeNamesThinking(version: number): boolean {
  return (
    version === RECORDING_NOTICE_WITH_THINKING ||
    version === RECORDING_NOTICE_WITH_THINKING_AND_FILES ||
    noticeNamesFullThinking(version)
  );
}

/** Whether the wording of that version says the model's reasoning may be stored in full. */
export function noticeNamesFullThinking(version: number): boolean {
  return (
    version === RECORDING_NOTICE_WITH_FULL_THINKING || version === RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES
  );
}

/** Whether the wording of that version says the content of the session's files is stored. */
export function noticeNamesFiles(version: number): boolean {
  return (
    version === RECORDING_NOTICE_WITH_FILES ||
    version === RECORDING_NOTICE_WITH_THINKING_AND_FILES ||
    version === RECORDING_NOTICE_WITH_FULL_THINKING_AND_FILES
  );
}

/** The question's wordings, from lib/i18n.ts (`recordingChoice`). */
type Wordings = {
  title: string;
  body: string;
  titleWithoutText: string;
  bodyWithoutText: string;
  bodyWithThinking: string;
  titleWithFiles: string;
  bodyWithFiles: string;
  bodyWithThinkingAndFiles: string;
  bodyWithFullThinking: string;
  bodyWithFullThinkingAndFiles: string;
};

/**
 * The question as asked for the offered version: its title and body, and the
 * version the answer carries. Both come from here, so the version sent is always
 * that of the wording shown (#426).
 */
export function askedNotice(
  wordings: Wordings,
  offered: unknown,
): { title: string; body: string; noticeVersion: number } {
  const noticeVersion = offeredNotice(offered);
  if (!noticeNamesText(noticeVersion)) {
    return { title: wordings.titleWithoutText, body: wordings.bodyWithoutText, noticeVersion };
  }
  const thinking = noticeNamesThinking(noticeVersion);
  const full = noticeNamesFullThinking(noticeVersion);
  if (noticeNamesFiles(noticeVersion)) {
    const body = full
      ? wordings.bodyWithFullThinkingAndFiles
      : thinking
        ? wordings.bodyWithThinkingAndFiles
        : wordings.bodyWithFiles;
    return { title: wordings.titleWithFiles, body, noticeVersion };
  }
  const body = full ? wordings.bodyWithFullThinking : thinking ? wordings.bodyWithThinking : wordings.body;
  return { title: wordings.title, body, noticeVersion };
}

/** What each wording says of the text; a new wording is added here with what it says. */
const NAMES_TEXT: Record<number, boolean> = {
  1: false,
  2: true,
  3: true,
  4: false,
  5: true,
  6: true,
  7: true,
  8: true,
  9: true,
};

/** The wording an answer that stands was given to, when this app does not know that wording. */
export const UNKNOWN_NOTICE = "unknown";

/** A wording this app knows, or `UNKNOWN_NOTICE` for one it does not. */
export type StandingNotice = number | typeof UNKNOWN_NOTICE;

export type StandingSays =
  | "text"
  | "thinking"
  | "files"
  | "thinking_files"
  | "full_thinking"
  | "full_thinking_files"
  | "no_text"
  | "unknown";

/**
 * What the wording of an answer that stands says of the text of messages:
 * "text" (stored), "thinking" (stored with summaries of the model's reasoning),
 * "files" (stored with the files' content), "thinking_files" (stored with both),
 * "full_thinking" and "full_thinking_files" (the same, the reasoning perhaps in full),
 * "no_text" (not stored), or "unknown" for a wording this app
 * does not know, such as one a newer API added. Nothing may be claimed of an
 * unknown wording either way. A value that names no wording at all is the first.
 */
export function standingNoticeSays(notice: unknown): StandingSays {
  if (typeof notice !== "number") return notice === UNKNOWN_NOTICE ? "unknown" : "no_text";
  if (!(notice in NAMES_TEXT)) return "unknown";
  if (noticeNamesFullThinking(notice)) return noticeNamesFiles(notice) ? "full_thinking_files" : "full_thinking";
  if (noticeNamesFiles(notice)) return noticeNamesThinking(notice) ? "thinking_files" : "files";
  if (noticeNamesThinking(notice)) return "thinking";
  return NAMES_TEXT[notice] ? "text" : "no_text";
}

/**
 * The notice version a request named, or null for one nobody was shown: a
 * whole number later than the wording there is now. A request that names none,
 * or anything that is not a version (a page rendered before versions existed
 * sends none), answered the first wording.
 */
export function noticeVersion(value: unknown): number | null {
  if (typeof value !== "number" || !Number.isInteger(value) || value < FIRST_RECORDING_NOTICE) {
    return FIRST_RECORDING_NOTICE;
  }
  return value <= LATEST_NOTICE ? value : null;
}
