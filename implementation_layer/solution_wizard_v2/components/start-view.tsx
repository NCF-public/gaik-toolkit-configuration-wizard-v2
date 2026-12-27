"use client";

import Image from "next/image";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { startSessionFromMessage } from "@/app/actions";
import { startText } from "@/lib/start-text";
import {
  AgentChoiceMenu,
  BackgroundChoice,
  ExampleChips,
  PaceChoice,
  startLines,
  useStartChips,
} from "@/components/chat-start";
import { AttachButton, AttachmentChips, type PendingAttachment } from "@/components/attachment-field";
import { ComposerCard } from "@/components/composer-card";
import type { ChatPanelLabels } from "@/lib/chat-activity";
import {
  MAX_ATTACHMENTS_PER_MESSAGE,
  attachmentSizeProblem,
  bytesTogether,
  postAttachment,
  type ChatAttachLabels,
  type UploadOutcome,
} from "@/lib/chat-attachments";
import { START_LINES_ROOM, withStartLines } from "@/lib/chat-background";
import { MAX_CHAT_MESSAGE_CHARS } from "@/lib/chat-limits";
import { firstMessageSignOuts, keepFirstMessage, updateFirstMessage, withUploads } from "@/lib/first-message";
import type { PersonalDataStrings } from "@/lib/personal-data";
import { FOCUS_START_EVENT } from "@/lib/shell";

export type StartViewLabels = {
  /** The chat's own words: the question, the lede, the chips. */
  panel: ChatPanelLabels;
  inputLabel: string;
  send: string;
  aiNotice: string;
  tooLong: string;
  failed: string;
  /** The account has started as many sessions as it may. */
  sessionLimit: string;
  /** Files can go with the first message: the session chat's own words for it. */
  attach?: ChatAttachLabels;
  /** The words for a file that seems to contain personal data. */
  personalData?: PersonalDataStrings;
};

/** A file picked on the start view: held here until the session exists. */
type StartAttachment = PendingAttachment & { file: File };

/** What the user's usage tier lets them choose for a new session, with its words. */
export type StartChoices = {
  /** The Lite tier: the wizard is always told that the user is not technical. */
  alwaysNonTechnical: boolean;
  /** More than one: the model is a choice. The first is the default. */
  models: Array<{ id: string; label: string; hint: string; effort: boolean }>;
  efforts: Array<{ value: string; label: string }>;
  defaultModel: string;
  model: string;
  effort: string;
  labels: { model: string; effort: string; effortDefault: string; notAllowed: string };
};

/**
 * Where a session starts: one field. The first message creates the session,
 * named from what it says, and the session's chat sends it as its first turn
 * (lib/first-message). Nothing exists before the send, and nothing typed is
 * lost when the session cannot be created. The field holds only what the user
 * writes: who they are and how much the wizard should ask are choices beside
 * it, told to the wizard as the first lines of the message that is sent
 * (lib/chat-background).
 *
 * Files can go with the first message, as with any other. There is no session
 * to keep them before the send, so they wait in this page: once the message
 * has created the session they are uploaded to it, through the same checks as
 * a file attached in the session's chat, and the message takes them by the
 * names the session gave them. When the session refuses one, or finds what
 * looks like personal data in one, the message is not sent: it waits in the
 * session's field with the files that arrived and the refused one saying why
 * (lib/first-message).
 */
export function StartView({ labels, choices }: { labels: StartViewLabels; choices: StartChoices | null }) {
  const { panel } = labels;
  const start = panel.start;
  const router = useRouter();
  const fieldId = useId();
  const noticeId = `${fieldId}-ai-notice`;
  const [input, setInput] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // The message is on its way: everything but the field steps back.
  const [leaving, setLeaving] = useState(false);
  const [model, setModel] = useState(choices?.model ?? "");
  const [effort, setEffort] = useState(choices?.effort ?? "");
  const choosesModel = (choices?.models.length ?? 0) > 1;
  const takesEffort = choices?.models.find((m) => m.id === model)?.effort ?? false;
  const field = useRef<HTMLTextAreaElement>(null);
  const box = useRef<HTMLDivElement>(null);
  // Also in a ref: a second Enter arrives before the first has re-rendered.
  const sending = useRef(false);
  // False once the user has left this view, or chosen a page that is still
  // loading, with files still on their way.
  const here = useRef(false);
  useEffect(() => {
    here.current = true;
    const onClick = (e: MouseEvent) => {
      const link = e.target instanceof Element ? e.target.closest<HTMLAnchorElement>("a[href]") : null;
      // One that opens in another tab leaves this view where it is.
      if (!link || link.target === "_blank" || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
      // So does a download (a session's ZIP).
      if (link.pathname.startsWith("/api/")) return;
      here.current = link.pathname === window.location.pathname;
    };
    document.addEventListener("click", onClick, true);
    return () => {
      document.removeEventListener("click", onClick, true);
      here.current = false;
    };
  }, []);
  const attach = labels.attach;
  const [attached, setAttached] = useState<StartAttachment[]>([]);
  const [attachNote, setAttachNote] = useState<string | null>(null);
  const attachmentKey = useRef(0);
  // A refused file (too large) is nothing to send and takes no place.
  const sendable = attached.filter((a) => a.state !== "failed");

  // Into the field, after what is already there (an example).
  const focusField = useCallback(() => {
    const el = field.current;
    if (!el) return;
    el.focus();
    el.setSelectionRange(el.value.length, el.value.length);
  }, []);

  // Text that reached the field before the page had loaded never went through
  // onChange: take it into the state, so the view shows and sends the same.
  useEffect(() => {
    const early = field.current?.value;
    if (early) setInput((current) => current || early);
  }, []);

  useEffect(() => {
    // Not on a touch screen, where the cursor would raise the keyboard.
    if (window.matchMedia("(pointer: fine)").matches) requestAnimationFrame(focusField);
    // "New session" pressed while this view is already open.
    window.addEventListener(FOCUS_START_EVENT, focusField);
    return () => window.removeEventListener(FOCUS_START_EVENT, focusField);
  }, [focusField]);

  const { background, chooseBackground, pace, choosePace, example, examplesShown, chooseExample } = useStartChips(
    input,
    setInput,
    panel,
    () => {
      field.current?.focus();
      requestAnimationFrame(focusField);
    },
  );

  // Each file is checked for size here; its type and content are the
  // session's to check, once there is one.
  function pickFiles(files: FileList | null) {
    if (!files?.length || !attach || sending.current) return;
    const room = MAX_ATTACHMENTS_PER_MESSAGE - sendable.length;
    const picked = Array.from(files);
    const taken = picked.slice(0, Math.max(0, room));
    setAttachNote(
      taken.length < picked.length ? attach.perMessage.replace("{n}", String(MAX_ATTACHMENTS_PER_MESSAGE)) : null,
    );
    setAttached((prev) => [
      ...prev,
      ...taken.map((file): StartAttachment => {
        const tooLarge = attachmentSizeProblem(file.size, attach.tooLarge);
        return tooLarge
          ? { key: ++attachmentKey.current, label: file.name, file, state: "failed", error: tooLarge }
          : { key: ++attachmentKey.current, label: file.name, file, state: "ready" };
      }),
    ]);
    setError(null);
    focusField();
  }

  function removeAttachment(item: PendingAttachment) {
    // On its way to the session: the message takes it.
    if (sending.current) return;
    setAttached((prev) => prev.filter((a) => a.key !== item.key));
    setAttachNote(null);
    focusField();
  }

  /**
   * Uploads the picked files to the session the message created, with the kept
   * message following: the session can be opened from the sidebar meanwhile.
   */
  async function uploadTo(sessionId: string, text: string, files: StartAttachment[], labels: ChatAttachLabels) {
    const names = files.map((a) => a.label);
    const outcomes = files.map((): UploadOutcome | null => null);
    const together = bytesTogether(files.map((a) => a.file));
    const show = (key: number, patch: Partial<StartAttachment>) =>
      setAttached((prev) => prev.map((a) => (a.key === key ? { ...a, ...patch } : a)));
    keepFirstMessage(sessionId, withUploads(text, names, outcomes));
    await Promise.all(
      files.map(async ({ key, file }, i) => {
        show(key, { state: "uploading" });
        const outcome = await postAttachment(sessionId, file, labels.failed, together);
        outcomes[i] = outcome;
        show(key, { ...outcome, state: "error" in outcome ? "failed" : "ready" });
        updateFirstMessage(sessionId, {
          ...withUploads(text, names, outcomes),
          fieldTop: box.current?.getBoundingClientRect().top,
        });
      }),
    );
  }

  async function send() {
    const files = attach ? sendable : [];
    // Files alone are a message too: it asks the wizard to look at them.
    const text = startText(input, field.current?.value) || (files.length && attach ? attach.onlyFiles : "");
    if (!text || sending.current) return;
    sending.current = true;
    setPending(true);
    setLeaving(true);
    setError(null);
    // Who the user is and how much to ask go ahead of their words, here and
    // not in the field.
    const message = withStartLines(
      text,
      startLines(panel, { background: choices?.alwaysNonTechnical ? "nonTechnical" : background, pace }),
    );
    const signOuts = firstMessageSignOuts();
    const result = await startSessionFromMessage(
      message,
      choices && choices.models.length > 0 ? { model: model === choices.defaultModel ? "" : model, effort: takesEffort ? effort : "" } : undefined,
    ).catch(() => ({ error: "failed" as const }));
    if (!result || "error" in result) {
      // The words stay in the field, to send again.
      sending.current = false;
      setPending(false);
      setLeaving(false);
      if (result?.error !== "empty") {
        setError(
          result?.error === "too_long"
            ? labels.tooLong
            : result?.error === "session_limit"
              ? labels.sessionLimit
              : result?.error === "choice_not_allowed" && choices
                ? choices.labels.notAllowed
                : labels.failed,
        );
      }
      return;
    }
    // The user signed out while the session was being created: nothing of
    // theirs is kept, and the view is free again.
    if (firstMessageSignOuts() !== signOuts) {
      sending.current = false;
      setPending(false);
      setLeaving(false);
      return;
    }
    // The field is not emptied: this view is left as it is for the session's
    // page, where the message appears as the conversation's first and the
    // chat's field starts from where this one stands.
    if (attach && files.length) {
      // The files go to the session before it opens, so the message can name them.
      await uploadTo(result.id, message, files, attach);
      // The user went on to another page, or is on the way: the message waits in its session.
      if (!here.current) return;
    } else keepFirstMessage(result.id, { text: message, fieldTop: box.current?.getBoundingClientRect().top });
    router.push(`/sessions/${result.id}`);
  }

  const stepsBack = leaving || undefined;

  return (
    <>
      <div aria-hidden className="start-backdrop" data-leaving={stepsBack} />
      <div
        data-testid="start-view"
        className="relative z-10 mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center-safe px-3 pb-[10dvh] pt-14 sm:px-4"
      >
        <div className="start-in start-leaves" data-leaving={stepsBack}>
          <h1 className="flex flex-col items-center gap-4 text-center">
            {/* The logo's own drawing, at a size that names the product. It
                arrives once, as the view opens (.logo-arrive in globals.css). */}
            <span className="logo-arrive">
              <Image
                src="/gaik-wordmark.svg"
                alt="GAIK"
                width={882}
                height={303}
                priority
                unoptimized
                className="h-12 w-auto sm:h-16"
              />
            </span>
            <span className="text-[1.875rem] font-semibold leading-tight tracking-[-0.02em] text-text-strong">
              Solution Wizard
            </span>
          </h1>

          <div className="mt-9 px-1 pb-4 text-center" data-testid="chat-start">
            <h2 className="text-lg font-medium text-text">{start.title}</h2>
            <p className="mx-auto mt-1 max-w-prose text-balance text-sm leading-relaxed text-text-secondary">
              {start.lede}
            </p>
          </div>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            void send();
          }}
        >
          <label htmlFor={fieldId} className="sr-only">
            {labels.inputLabel}
          </label>
          {/* Over the field, as in the session's chat. */}
          {attach && (
            <AttachmentChips
              labels={attach}
              attached={attached}
              note={attachNote}
              personalData={labels.personalData}
              onRemove={removeAttachment}
              locked={pending}
            />
          )}
          {/* The view's one control, and the one thing on it that is lifted off
              the page: the field, the two choices, and the send button. */}
          <ComposerCard
            fieldRef={field}
            boxRef={box}
            fieldId={fieldId}
            value={input}
            onChange={(value) => {
              setInput(value);
              setError(null);
            }}
            onEnter={() => void send()}
            // The choices' lines go in front of what is typed here.
            maxLength={MAX_CHAT_MESSAGE_CHARS - START_LINES_ROOM}
            readOnly={pending}
            placeholder={start.placeholder}
            describedBy={noticeId}
            large
            tools={
              <>
                {!choices?.alwaysNonTechnical && (
                  <BackgroundChoice labels={panel} chosen={background} onChoose={chooseBackground} crowded={choosesModel} />
                )}
                <PaceChoice labels={panel} chosen={pace} onChoose={choosePace} crowded={choosesModel} />
                {choices && choosesModel && (
                  <AgentChoiceMenu
                    name={choices.labels.model}
                    testId="start-model"
                    icon="shapes"
                    options={choices.models.map((m) => ({ value: m.id, label: m.label, hint: m.hint }))}
                    chosen={model}
                    onChoose={(value) => {
                      setModel(value);
                      focusField();
                    }}
                  />
                )}
                {choices && takesEffort && (
                  <AgentChoiceMenu
                    name={choices.labels.effort}
                    testId="start-effort"
                    icon="brain"
                    options={[
                      { value: "", label: choices.labels.effortDefault, hint: "" },
                      ...choices.efforts.map((e) => ({ ...e, hint: "" })),
                    ]}
                    chosen={effort}
                    onChoose={(value) => {
                      setEffort(value);
                      focusField();
                    }}
                  />
                )}
              </>
            }
            leading={
              attach ? (
                <AttachButton
                  labels={attach}
                  disabled={pending || sendable.length >= MAX_ATTACHMENTS_PER_MESSAGE}
                  onPick={pickFiles}
                />
              ) : undefined
            }
            sendLabel={labels.send}
            sendDisabled={pending}
            // Files alone are a message too (send): the button fills for them.
            sendReady={sendable.length > 0}
            sendBusy={pending}
          />
          {error && (
            <p role="alert" data-testid="start-error" className="mt-2 px-1 text-sm text-danger-text">
              {error}
            </p>
          )}
          {/* Always in view: the replies come from an AI (AI Act art. 50(1)). */}
          <p
            id={noticeId}
            data-testid="chat-ai-notice"
            className="mt-1.5 px-1 text-center text-xs text-text-muted"
          >
            {labels.aiNotice}
          </p>
          {/* The examples sit under the field they fill. */}
          <div className="start-leaves mt-4" data-leaving={stepsBack}>
            <ExampleChips
              labels={start}
              chosen={example}
              offered={examplesShown}
              onChoose={chooseExample}
            />
          </div>
        </form>
      </div>
    </>
  );
}
