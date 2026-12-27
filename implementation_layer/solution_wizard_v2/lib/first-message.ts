/**
 * The message that starts a session, on its way from the start view to the
 * session's chat.
 *
 * A session is created by its first message, on a page that has no chat yet.
 * The start view keeps the message here under the new session's id and opens
 * the session; that page's chat sends it as a normal chat turn, so a message
 * reaches the wizard by one path only. It travels in this browser tab's
 * sessionStorage (as lib/case-chat does), with a copy in memory for a browser
 * that blocks storage: the move between the two pages keeps this module alive.
 *
 * The message is kept until the wizard has started on a turn
 * (dropFirstMessage). It was removed as the session's page read it, and a
 * first turn the wizard refused (no free slot, too many messages a minute)
 * was gone after a reload, in a session named after it. The chat sends it
 * once: a message read before comes back marked `sentBefore`, and goes into
 * the field instead of out again.
 *
 * Files attached on the start view are uploaded to the new session before it
 * opens, and travel here by the names the session keeps them under. A file the
 * session refused travels by its own name and the reason: the message then
 * waits in the field with the files that arrived, so nothing goes out without
 * a file the user meant it to take.
 */

import { MAX_ATTACHMENTS_PER_MESSAGE } from "./chat-attachments";
import { isReference } from "./upload-review";

/** A file the session refused, by the name it was picked under, with why. */
export type RefusedAttachment = {
  label: string;
  error: string;
  /** A content check refusal's: a review can be asked for by it (lib/upload-review). */
  reference?: string;
};

export type FirstMessage = {
  text: string;
  /** Where the start view's field stood in the window, in px from its top. */
  fieldTop?: number;
  /** Files the session holds that go with the message, by the names their upload gave them. */
  attachments?: string[];
  /** Files the session refused: the message waits in the field instead of going out. */
  refused?: RefusedAttachment[];
};

/** The kept message as the session's chat reads it. */
export type PendingFirstMessage = FirstMessage & {
  /** An earlier reading already sent it (this page before a reload, say): it is not sent again. */
  sentBefore: boolean;
};

type Kept = FirstMessage & { sent?: boolean };

const pendingKey = (sessionId: string) => `gaik-wizard:pending-first-message:${sessionId}`;
const inMemory = new Map<string, Kept>();

function asNames(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((name): name is string => typeof name === "string" && name !== "").slice(0, MAX_ATTACHMENTS_PER_MESSAGE);
}

function asRefused(value: unknown): RefusedAttachment[] {
  if (!Array.isArray(value)) return [];
  return value
    .flatMap((item) => {
      const { label, error, reference } = (item ?? {}) as Record<string, unknown>;
      if (typeof label !== "string" || !label || typeof error !== "string") return [];
      return [{ label, error, ...(isReference(reference) ? { reference } : {}) }];
    })
    .slice(0, MAX_ATTACHMENTS_PER_MESSAGE);
}

/** The message's files, as the kept message carries them: none is no field. */
function filesOf(message: FirstMessage): Pick<FirstMessage, "attachments" | "refused"> {
  const attachments = asNames(message.attachments);
  const refused = asRefused(message.refused);
  return {
    ...(attachments.length ? { attachments } : {}),
    ...(refused.length ? { refused } : {}),
  };
}

function asKept(value: unknown): Kept | null {
  if (!value || typeof value !== "object") return null;
  const { text, fieldTop, sent } = value as Record<string, unknown>;
  if (typeof text !== "string" || !text.trim()) return null;
  return {
    text,
    ...(typeof fieldTop === "number" && Number.isFinite(fieldTop) ? { fieldTop } : {}),
    ...filesOf(value as FirstMessage),
    ...(sent === true ? { sent: true } : {}),
  };
}

function store(sessionId: string, kept: Kept): void {
  inMemory.set(sessionId, kept);
  try {
    window.sessionStorage.setItem(pendingKey(sessionId), JSON.stringify(kept));
  } catch {
    // Storage blocked: the copy in memory carries it.
  }
}

/** Keeps the message for the session page's chat. */
export function keepFirstMessage(sessionId: string, message: FirstMessage): void {
  store(sessionId, {
    text: message.text,
    ...(message.fieldTop === undefined ? {} : { fieldTop: message.fieldTop }),
    ...filesOf(message),
  });
}

/**
 * The kept message, or null when there is none. It stays kept, marked as read:
 * the first reading is the one that sends it (`sentBefore` false), every later
 * one finds it already sent. Content that is not a message is removed.
 *
 * With `hold`, the reading does not count as the sending: the chat keeps the
 * message waiting (for the recording answer) and says when it goes out
 * (`markFirstMessageSent`). A page loaded again meanwhile gets it to wait
 * again, without `fieldTop`: only the first reading comes from the start view.
 */
export function pendingFirstMessage(
  sessionId: string,
  { hold = false }: { hold?: boolean } = {},
): PendingFirstMessage | null {
  const kept = readKept(sessionId);
  if (!kept) return null;
  const sentBefore = kept.sent === true;
  if (!sentBefore && !hold) store(sessionId, { ...kept, sent: true });
  // Held back: it waits unsent, but where the start view's field stood is for
  // this reading only. A page loaded again has no start view to arrive from.
  if (!sentBefore && hold && kept.fieldTop !== undefined) store(sessionId, { text: kept.text, ...filesOf(kept) });
  const { text, fieldTop } = kept;
  return { text, ...(fieldTop === undefined ? {} : { fieldTop }), ...filesOf(kept), sentBefore };
}

/**
 * The refused files the user has not taken off: a reload shows only these. The
 * message is in the field by then, so it counts as handed over: a reload puts
 * it there again and never sends it by itself.
 */
export function keepRefused(sessionId: string, refused: RefusedAttachment[]): void {
  const kept = readKept(sessionId);
  if (kept) store(sessionId, { ...kept, refused, sent: true });
}

/** The kept message as storage (or, where storage is blocked, memory) has it. */
function readKept(sessionId: string): Kept | null {
  let kept = inMemory.get(sessionId) ?? null;
  try {
    const stored = window.sessionStorage.getItem(pendingKey(sessionId));
    if (stored !== null) {
      let read: Kept | null = null;
      try {
        read = asKept(JSON.parse(stored));
      } catch {
        // Not JSON: not a message.
      }
      if (read) kept = read;
      else window.sessionStorage.removeItem(pendingKey(sessionId));
    }
  } catch {
    // Storage blocked: the copy in memory stands.
  }
  return kept;
}

/** The message a reading held back is on its way to the wizard now. */
export function markFirstMessageSent(sessionId: string): void {
  const kept = pendingFirstMessage(sessionId, { hold: true });
  if (kept && !kept.sentBefore) {
    store(sessionId, {
      text: kept.text,
      ...(kept.fieldTop === undefined ? {} : { fieldTop: kept.fieldTop }),
      ...filesOf(kept),
      sent: true,
    });
  }
}

/** The wizard has started on a turn of this session: nothing is left to hand over. */
export function dropFirstMessage(sessionId: string): void {
  inMemory.delete(sessionId);
  try {
    window.sessionStorage.removeItem(pendingKey(sessionId));
  } catch {
    // Storage blocked: there was only the copy in memory.
  }
}
