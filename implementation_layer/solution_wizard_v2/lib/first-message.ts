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
 * opens. The message is kept before the first of them leaves, with the files
 * still on their way (`uploading`), and again as each upload ends: the session
 * is in the sidebar already, and its chat shows the message waiting for its
 * files when it is opened meanwhile. An upload ends with the page that was
 * sending it, so a file still on its way after a reload was cut off.
 *
 * An uploaded file travels by the name the session keeps it under, a refused
 * one by its own name and the reason. A message with a refused file, or with a
 * file that seems to contain personal data, waits in the field: nothing goes
 * out without a file the user meant it to take, or before they have seen the
 * warning a file attached in the chat gets.
 *
 * The message is the user's content: sign-out clears it (dropFirstMessages).
 */

import { MAX_ATTACHMENTS_PER_MESSAGE, type DraftAttachment, type UploadOutcome } from "./chat-attachments";
import { personalDataFound, type PersonalDataFound } from "./personal-data";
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
  /** Files on their way to the session, by the names they were picked under: nothing goes out before they are there. */
  uploading?: string[];
  /** Files the session holds that go with the message, by the names their upload gave them. */
  attachments?: string[];
  /** What the api found in them that looks like personal data, by name: the message waits in the field. */
  found?: Record<string, PersonalDataFound>;
  /** Files the session refused: the message waits in the field instead of going out. */
  refused?: RefusedAttachment[];
};

/** The kept message as the session's chat reads it. */
export type PendingFirstMessage = FirstMessage & {
  /** An earlier reading already sent it (this page before a reload, say): it is not sent again. */
  sentBefore: boolean;
  /** Files whose upload ended with the page that was sending them. */
  cutOff?: string[];
};

type Kept = FirstMessage & { sent?: boolean };

const PREFIX = "gaik-wizard:pending-first-message:";
const pendingKey = (sessionId: string) => `${PREFIX}${sessionId}`;
const inMemory = new Map<string, Kept>();
/** The sessions this page is uploading the first message's files to. */
const uploadingHere = new Set<string>();
const listeners = new Map<string, Set<() => void>>();
const tell = (sessionId: string) => [...(listeners.get(sessionId) ?? [])].forEach((changed) => changed());
let signOuts = 0;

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

/** The findings of the message's own files. */
function asFound(value: unknown, names: string[]): Record<string, PersonalDataFound> {
  if (!value || typeof value !== "object") return {};
  return Object.fromEntries(
    names.flatMap((name) => {
      const found = Object.hasOwn(value, name)
        ? personalDataFound({ personal_data: { found: (value as Record<string, unknown>)[name] } })
        : null;
      return found ? [[name, found]] : [];
    }),
  );
}

/** The message's files, as the kept message carries them: none is no field. */
function filesOf(message: FirstMessage): Pick<FirstMessage, "uploading" | "attachments" | "found" | "refused"> {
  const uploading = asNames(message.uploading);
  const attachments = asNames(message.attachments);
  const found = asFound(message.found, attachments);
  const refused = asRefused(message.refused);
  return {
    ...(uploading.length ? { uploading } : {}),
    ...(attachments.length ? { attachments } : {}),
    ...(Object.keys(found).length ? { found } : {}),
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
  const files = filesOf(message);
  if (files.uploading) uploadingHere.add(sessionId);
  else uploadingHere.delete(sessionId);
  store(sessionId, {
    text: message.text,
    ...(message.fieldTop === undefined ? {} : { fieldTop: message.fieldTop }),
    ...files,
  });
}

/**
 * The message as its uploads stand: `outcomes` goes with `labels`, the names
 * the files were picked under, and is null for one still on its way.
 */
export function withUploads(text: string, labels: string[], outcomes: (UploadOutcome | null)[]): FirstMessage {
  const uploading: string[] = [];
  const attachments: string[] = [];
  const found: Record<string, PersonalDataFound> = {};
  const refused: RefusedAttachment[] = [];
  labels.forEach((label, i) => {
    const outcome = outcomes[i];
    if (!outcome) uploading.push(label);
    else if ("error" in outcome) refused.push({ label, ...outcome });
    else {
      attachments.push(outcome.name);
      if (outcome.personalData) found[outcome.name] = outcome.personalData;
    }
  });
  return { text, uploading, attachments, found, refused };
}

/**
 * An upload of the message's files ended: keeps it as it stands now, and tells
 * the session's chat if it is open. Nothing is kept again once the message is
 * gone (the user signed out while a file was on its way).
 */
export function updateFirstMessage(sessionId: string, message: FirstMessage): void {
  if (!uploadingHere.has(sessionId)) return;
  keepFirstMessage(sessionId, message);
  tell(sessionId);
}

/** Calls `changed` when an upload of the session's first message ends, or the message is gone. Returns the unsubscribe. */
export function onFirstMessageUpdate(sessionId: string, changed: () => void): () => void {
  const own = listeners.get(sessionId) ?? new Set();
  listeners.set(sessionId, own.add(changed));
  return () => {
    own.delete(changed);
    if (!own.size && listeners.get(sessionId) === own) listeners.delete(sessionId);
  };
}

/** The files the kept message knows the session holds, for a chat that could not ask the session. */
export function firstMessageFiles(sessionId: string): DraftAttachment[] {
  const { attachments = [], found = {} } = readKept(sessionId) ?? {};
  return attachments.map((name) => ({
    name,
    bytes: 0,
    ...(found[name] ? { personal_data: { found: found[name] } } : {}),
  }));
}

/**
 * The kept message, or null when there is none. It stays kept, marked as read:
 * the first reading is the one that sends it (`sentBefore` false), every later
 * one finds it already sent. Content that is not a message is removed. While
 * its files are on their way no reading sends it.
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
  const onTheirWay = Boolean(kept.uploading) && uploadingHere.has(sessionId);
  if (!sentBefore && !hold && !onTheirWay) store(sessionId, { ...kept, sent: true });
  // Held back: it waits unsent, but where the start view's field stood is for
  // this reading only. A page loaded again has no start view to arrive from.
  if (!sentBefore && hold && kept.fieldTop !== undefined) store(sessionId, { text: kept.text, ...filesOf(kept) });
  const { text, fieldTop } = kept;
  const { uploading, ...files } = filesOf(kept);
  return {
    text,
    ...(fieldTop === undefined ? {} : { fieldTop }),
    ...(uploading ? (onTheirWay ? { uploading } : { cutOff: uploading }) : {}),
    ...files,
    sentBefore,
  };
}

/**
 * The refused files the user has not taken off: a reload shows only these. The
 * message is in the field by then, so it counts as handed over: a reload puts
 * it there again and never sends it by itself.
 */
export function keepRefused(sessionId: string, refused: RefusedAttachment[]): void {
  const kept = readKept(sessionId);
  if (kept) store(sessionId, { ...kept, uploading: undefined, refused, sent: true });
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

/** The wizard has started on a turn of this session, or the session is deleted: nothing is left to hand over. */
export function dropFirstMessage(sessionId: string): void {
  inMemory.delete(sessionId);
  uploadingHere.delete(sessionId);
  try {
    window.sessionStorage.removeItem(pendingKey(sessionId));
  } catch {
    // Storage blocked: there was only the copy in memory.
  }
  tell(sessionId);
}

/** As the user signs out: no first message of theirs stays in this tab. */
export function dropFirstMessages(): void {
  signOuts += 1;
  inMemory.clear();
  uploadingHere.clear();
  try {
    const store = window.sessionStorage;
    const names = Array.from({ length: store.length }, (_, i) => store.key(i));
    for (const name of names) if (name?.startsWith(PREFIX)) store.removeItem(name);
  } catch {
    // Storage blocked: there were only the copies in memory.
  }
  [...listeners.keys()].forEach(tell);
}

/** Grows as the user signs out: a message whose session was still being created then is not kept. */
export const firstMessageSignOuts = () => signOuts;
