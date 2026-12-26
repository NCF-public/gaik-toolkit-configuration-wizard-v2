"use client";

import { useState } from "react";
import {
  APPEAL_NOTE_MAX_CHARS,
  type RefusedUpload,
  type UploadReview,
  type UploadReviewStrings,
  appealErrorText,
  reviewState,
} from "@/lib/upload-review";
import { Icon } from "./icons";

/**
 * Under a refused upload: its reference and a short form to ask a person to
 * review it (lib/upload-review). The file the page still holds is sent again;
 * after a reload the person attaches it themselves.
 */
export function UploadAppeals({
  sessionId,
  refused,
  s,
}: {
  sessionId: string;
  refused: RefusedUpload[];
  s: UploadReviewStrings;
}) {
  if (refused.length === 0) return null;
  return (
    <div className="mt-2 space-y-2" data-testid="upload-appeals">
      {refused.map((r) => (
        <UploadAppeal key={r.reference} sessionId={sessionId} refused={r} s={s} />
      ))}
    </div>
  );
}

function UploadAppeal({ sessionId, refused, s }: { sessionId: string; refused: RefusedUpload; s: UploadReviewStrings }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [chosen, setChosen] = useState<File | null>(null);
  const [sending, setSending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [sent, setSent] = useState(false);
  const file = chosen ?? refused.file ?? null;

  async function send() {
    if (!file) {
      setProblem(s.errors.noFile);
      return;
    }
    setSending(true);
    setProblem(null);
    try {
      const form = new FormData();
      form.append("note", note);
      form.append("file", file, file.name);
      const res = await fetch(
        `/api/sessions/${encodeURIComponent(sessionId)}/upload-refusals/${encodeURIComponent(refused.reference)}/appeal`,
        { method: "POST", body: form },
      );
      if (res.ok) {
        setSent(true);
        setOpen(false);
      } else {
        setProblem(appealErrorText(res.status, await res.json().catch(() => ({})), s));
      }
    } catch {
      setProblem(s.errors.failed);
    } finally {
      setSending(false);
    }
  }

  return (
    <div className="rounded-md border border-border px-3 py-2 text-sm" data-testid="upload-appeal">
      <p className="text-text">
        <span className="font-medium">{refused.name}</span>: {s.refused}{" "}
        <span className="text-text-muted">
          {s.reference}: <span className="font-mono" data-testid="upload-appeal-reference">{refused.reference}</span>
        </span>
      </p>
      {sent ? (
        <p className="mt-1 text-text-muted" role="status" data-testid="upload-appeal-sent">{s.sent}</p>
      ) : open ? (
        <div className="mt-2 space-y-2">
          <p className="text-xs text-text-muted">{s.intro}</p>
          <label className="block text-xs text-text-muted">
            {s.noteLabel}
            <textarea
              className="input-field mt-1 min-h-16"
              value={note}
              maxLength={APPEAL_NOTE_MAX_CHARS}
              onChange={(e) => setNote(e.target.value)}
              data-testid="upload-appeal-note"
            />
          </label>
          <label className="block text-xs text-text-muted">
            {s.fileLabel}
            <input
              type="file"
              className="mt-1 block text-xs"
              onChange={(e) => setChosen(e.target.files?.[0] ?? null)}
              data-testid="upload-appeal-file"
            />
          </label>
          {file && <p className="text-xs text-text-muted">{s.attached.replace("{name}", file.name)}</p>}
          {problem && (
            <p className="text-xs text-danger-text" role="alert" data-testid="upload-appeal-problem">{problem}</p>
          )}
          <div className="flex gap-2">
            <button type="button" className="btn-secondary" disabled={sending} onClick={() => void send()} data-testid="upload-appeal-send">
              {sending && <Icon name="loaderCircle" size={14} className="animate-spin" />}
              {sending ? s.sending : s.send}
            </button>
            <button type="button" className="btn-secondary" disabled={sending} onClick={() => setOpen(false)}>
              {s.cancel}
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className="btn-secondary mt-1.5 py-1 text-xs" onClick={() => setOpen(true)} data-testid="upload-appeal-open">
          {s.askReview}
        </button>
      )}
    </div>
  );
}

/** What became of the files sent for review: waiting, allowed or still refused. */
export function UploadReviewStatus({
  sessionId,
  reviews,
  s,
}: {
  sessionId: string;
  reviews: UploadReview[];
  s: UploadReviewStrings;
}) {
  if (reviews.length === 0) return null;
  const lost = reviews.filter((r) => reviewState(r) === "lost");
  return (
    <div className="mt-2 px-1 text-xs text-text-secondary" data-testid="upload-review-status">
      <p className="font-medium">{s.status.title}</p>
      <ul className="m-0 list-none p-0">
        {reviews.map((r) => (
          <li key={r.reference}>
            {/* The file's name is not stored; its type and the reference's start tell two apart. */}
            {r.kind.toUpperCase()} (<span className="font-mono">{r.reference.slice(0, 8)}</span>):{" "}
            {s.status[reviewState(r)]}
          </li>
        ))}
      </ul>
      <UploadAppeals
        sessionId={sessionId}
        refused={lost.map((r) => ({ reference: r.reference, name: r.kind.toUpperCase() }))}
        s={s}
      />
    </div>
  );
}

/** The line where files are added, while the api's content check is on. */
export function UploadCheckNote({ s, className = "" }: { s: UploadReviewStrings; className?: string }) {
  return (
    <span className={className} data-testid="upload-check-note">
      {s.checkNote}
    </span>
  );
}
