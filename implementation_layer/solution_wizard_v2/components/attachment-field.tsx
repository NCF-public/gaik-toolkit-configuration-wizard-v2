"use client";

import { useRef } from "react";
import { CHAT_ATTACHMENT_ACCEPT, type ChatAttachLabels } from "@/lib/chat-attachments";
import { personalDataWarning, type PersonalDataFound, type PersonalDataStrings } from "@/lib/personal-data";
import { FileIcon } from "./file-icon";
import { Icon } from "./icons";

/** A file in the message field, from its pick until the message takes it. */
export type PendingAttachment = {
  key: number;
  /** The file's own name, as picked. */
  label: string;
  state: "uploading" | "ready" | "failed";
  /** The name the session keeps it under. */
  name?: string;
  error?: string;
  /** What the api found in it that looks like personal data. */
  personalData?: PersonalDataFound | null;
};

/**
 * The paperclip and its file picker: the session's chat and the start view
 * draw the same one, before the text (ComposerCard's `leading`).
 */
export function AttachButton({
  labels,
  disabled,
  onPick,
}: {
  labels: ChatAttachLabels;
  disabled: boolean;
  onPick: (files: FileList | null) => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <>
      <button
        type="button"
        onClick={() => input.current?.click()}
        disabled={disabled}
        aria-label={labels.attach}
        title={labels.attach}
        data-testid="chat-attach"
        className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-text-muted transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface-muted hover:text-text active:scale-90 disabled:cursor-not-allowed disabled:opacity-40 disabled:active:scale-100"
      >
        <Icon name="paperclip" size={17} />
      </button>
      <input
        ref={input}
        type="file"
        multiple
        accept={CHAT_ATTACHMENT_ACCEPT}
        className="sr-only"
        tabIndex={-1}
        aria-hidden
        data-testid="chat-attach-input"
        onChange={(e) => {
          onPick(e.target.files);
          // The same file can be picked again after it was taken off.
          e.target.value = "";
        }}
      />
    </>
  );
}

/**
 * The files the next message takes, as chips over the field, with why a file
 * was refused and what not to attach. In the page while files can be
 * attached, even with none: a live region put in with its text already there
 * is often not read out.
 */
export function AttachmentChips({
  labels,
  attached,
  note,
  personalData,
  onRemove,
  locked = false,
}: {
  labels: ChatAttachLabels;
  attached: PendingAttachment[];
  /** A line about the files as a whole (too many for one message, say). */
  note: string | null;
  /** The words for a file that seems to contain personal data. */
  personalData?: PersonalDataStrings;
  onRemove: (item: PendingAttachment) => void;
  /** The files are on their way with the message: none can be taken off. */
  locked?: boolean;
}) {
  return (
    <div className={attached.length > 0 || note ? "mb-2" : undefined} data-testid="chat-attachments">
      {attached.length > 0 && (
        <ul className="m-0 flex list-none flex-wrap gap-1.5 p-0">
          {attached.map((a) => (
            <li
              key={a.key}
              data-testid="chat-attachment"
              data-state={a.state}
              className={`chat-chip-in m-0 flex max-w-full items-center gap-1.5 rounded-md border py-0.5 pl-2 pr-0.5 text-xs ${
                a.state === "failed"
                  ? "border-danger-border bg-danger-bg text-danger-text"
                  : "border-border bg-surface-muted text-text"
              }`}
            >
              {a.state === "uploading" ? (
                <Icon name="loaderCircle" size={13} className="shrink-0 animate-spin motion-reduce:animate-none" />
              ) : (
                <FileIcon name={a.label} size={13} />
              )}
              <span className="min-w-0 truncate" title={a.label}>
                {a.label}
              </span>
              {a.state === "uploading" && <span className="sr-only">{labels.uploading}</span>}
              <button
                type="button"
                onClick={() => onRemove(a)}
                disabled={locked}
                aria-label={`${labels.remove}: ${a.label}`}
                title={labels.remove}
                data-testid="chat-attachment-remove"
                className="hit-area inline-flex h-6 w-6 shrink-0 items-center justify-center rounded transition-colors duration-150 hover:bg-text/10 active:bg-text/20 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent"
              >
                <Icon name="x" size={13} />
              </button>
            </li>
          ))}
        </ul>
      )}
      {/* Why a file was refused, and what not to attach: read out as they come. */}
      <div role="status" className="space-y-0.5 px-1 text-xs [&:not(:empty)]:mt-1">
        {attached
          .filter((a) => a.state === "failed" && a.error)
          .map((a) => (
            <p key={a.key} className="m-0 text-danger-text" data-testid="chat-attachment-error">
              {a.label}: {a.error}
            </p>
          ))}
        {personalData &&
          attached.map((a) =>
            a.state === "ready" && a.personalData ? (
              <p key={a.key} className="m-0 text-warning-text" data-testid="chat-attachment-personal-data">
                {personalDataWarning(a.label, a.personalData, personalData)}
              </p>
            ) : null,
          )}
        {note && <p className="m-0 text-warning-text">{note}</p>}
        {attached.some((a) => a.state !== "failed") && <p className="m-0 text-text-muted">{labels.reminder}</p>}
      </div>
    </div>
  );
}
