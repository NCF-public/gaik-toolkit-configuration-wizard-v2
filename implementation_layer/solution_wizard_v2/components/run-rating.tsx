"use client";

// The thumbs on a test run's result (M4). A click on a thumb saves it at once,
// like a chat's thumbs, and opens an optional comment box: Send adds the
// comment, Close (or Escape) leaves the thumb alone. The saved thumb stays
// marked, after a reload too (read from the session's ratings); the other thumb
// replaces it, and a click on the marked one takes the rating back. The page
// shows this only in a session whose user allowed storing; should the api say
// otherwise (409 rating_not_asked), it goes away.

import { useEffect, useId, useRef, useState } from "react";
import { Icon } from "@/components/icons";
import { onRecordingAnswered } from "@/lib/recording-answer";
import type { Dict } from "@/lib/i18n";
import {
  RATING_COMMENT_MAX,
  RATING_NOT_ASKED,
  commentLength,
  ratingsByRun,
  runRating,
  type RatingValue,
  type RunRating as SavedRating,
} from "@/lib/run-rating";

type Status = "idle" | "sending" | "sent" | "removed" | "failed" | "limited";

const THUMBS: { value: RatingValue; icon: "thumbsUp" | "thumbsDown" }[] = [
  { value: "up", icon: "thumbsUp" },
  { value: "down", icon: "thumbsDown" },
];

export function RunRating({
  sessionId,
  runId,
  labels,
  initial = null,
  checkRecording = false,
}: {
  sessionId: string;
  runId: string;
  labels: Dict["runRating"];
  /** The run's saved rating, where the caller has it; otherwise it is read here. */
  initial?: SavedRating | null;
  /** The page did not know the storing answer: show the thumbs only once the session says "stored". */
  checkRecording?: boolean;
}) {
  const [saved, setSaved] = useState<SavedRating | null>(initial);
  const [chosen, setChosen] = useState<RatingValue | null>(initial?.rating ?? null);
  const [open, setOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [status, setStatus] = useState<Status>("idle");
  const [refused, setRefused] = useState(false);
  // Unknown while the session's storing answer is read; shown only for "stored".
  const [allowed, setAllowed] = useState<boolean | null>(checkRecording ? null : true);
  const touched = useRef(false);
  const field = useRef<HTMLTextAreaElement>(null);
  const uid = useId();

  // The rating this run was given before, unless the user has already clicked.
  useEffect(() => {
    if (initial) return;
    let gone = false;
    fetch(`/api/sessions/${encodeURIComponent(sessionId)}/ratings`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((body) => {
        const mine = ratingsByRun(body)[runId];
        if (gone || touched.current || !mine) return;
        setSaved(mine);
        setChosen(mine.rating);
      })
      .catch(() => {
        // Not marked is all a failed read costs.
      });
    return () => {
      gone = true;
    };
  }, [sessionId, runId, initial]);

  // The storing question may be answered in the chat while the result is shown.
  const [answers, setAnswers] = useState(0);
  useEffect(() => {
    if (!checkRecording) return;
    return onRecordingAnswered((answered) => {
      if (answered === sessionId) setAnswers((n) => n + 1);
    });
  }, [sessionId, checkRecording]);

  useEffect(() => {
    if (!checkRecording) return;
    let gone = false;
    fetch(`/api/sessions/${encodeURIComponent(sessionId)}/recording`, { cache: "no-store" })
      .then((res) => (res.ok ? res.json() : null))
      .then((body: { recording?: unknown } | null) => {
        if (!gone) setAllowed(body?.recording === "stored");
      })
      .catch(() => {
        if (!gone) setAllowed(false);
      });
    return () => {
      gone = true;
    };
  }, [sessionId, checkRecording, answers]);

  useEffect(() => {
    if (open) field.current?.focus();
  }, [open]);

  if (refused || !allowed) return null;

  const ratingUrl = `/api/sessions/${encodeURIComponent(sessionId)}/runs/${encodeURIComponent(runId)}/rating`;

  /** What a refused answer means here; true when the answer was a success. */
  async function settled(res: Response): Promise<boolean> {
    if (res.status === 409) {
      const body = (await res.json().catch(() => null)) as { error?: unknown } | null;
      if (body?.error === RATING_NOT_ASKED) {
        setRefused(true);
        return false;
      }
    }
    if (res.status === 429) {
      setStatus("limited");
      return false;
    }
    if (!res.ok) {
      setStatus("failed");
      return false;
    }
    return true;
  }

  async function save(rating: RatingValue, text: string | null, close: boolean) {
    setStatus("sending");
    try {
      const res = await fetch(ratingUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ rating, comment: text }),
      });
      if (!(await settled(res))) return;
      const kept = runRating(await res.json().catch(() => null));
      if (!kept) {
        setStatus("failed");
        return;
      }
      setSaved(kept);
      setChosen(kept.rating);
      if (close) setOpen(false);
      setStatus("sent");
    } catch {
      setStatus("failed");
    }
  }

  async function remove() {
    setStatus("sending");
    try {
      if (!(await settled(await fetch(ratingUrl, { method: "DELETE" })))) return;
      setSaved(null);
      setChosen(null);
      setOpen(false);
      setComment("");
      setStatus("removed");
    } catch {
      setStatus("failed");
    }
  }

  function pick(value: RatingValue) {
    if (status === "sending") return;
    touched.current = true;
    if (saved?.rating === value) {
      void remove();
      return;
    }
    // The thumb is saved now, with the comment given earlier (the api replaces
    // the whole rating); the box offers that comment to change.
    const earlier = saved?.comment ?? null;
    if (!open) setComment(earlier ?? "");
    setChosen(value);
    setOpen(true);
    void save(value, earlier, false);
  }

  function editComment() {
    setComment(saved?.comment ?? "");
    setOpen(true);
  }

  function closeBox() {
    setOpen(false);
    // A thumb whose saving failed is not shown as given.
    setChosen(saved?.rating ?? null);
  }

  const length = commentLength(comment.trim());
  const tooLong = length > RATING_COMMENT_MAX;
  const sending = status === "sending";

  return (
    <div className="flex flex-col gap-2" data-testid="run-rating" data-run-id={runId}>
      <div role="group" aria-labelledby={`${uid}-q`} className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <span id={`${uid}-q`} className="text-sm text-text-secondary">
          {labels.question}
        </span>
        <span className="flex gap-1.5">
          {THUMBS.map(({ value, icon }) => (
            <button
              key={value}
              type="button"
              aria-pressed={chosen === value}
              aria-label={labels[value]}
              title={saved?.rating === value ? labels.remove : labels[value]}
              disabled={sending}
              onClick={() => pick(value)}
              data-testid={`run-rating-${value}`}
              className={`inline-flex h-9 w-9 items-center justify-center rounded-md border transition-colors duration-150 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-brand disabled:opacity-60 ${
                chosen === value
                  ? "border-brand bg-brand-soft text-brand-text"
                  : "border-border bg-surface text-text-muted hover:border-brand hover:text-brand-text"
              }`}
            >
              <Icon name={icon} size={16} />
            </button>
          ))}
        </span>
      </div>

      {open && (
        <form
          className="flex flex-col gap-1.5"
          data-testid="run-rating-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (!tooLong && chosen) void save(chosen, comment.trim() || null, true);
          }}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.preventDefault();
              closeBox();
            }
          }}
        >
          <label htmlFor={`${uid}-c`} className="text-xs font-medium text-text-secondary">
            {labels.commentLabel}
          </label>
          <textarea
            ref={field}
            id={`${uid}-c`}
            rows={3}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            aria-describedby={`${uid}-h ${uid}-n`}
            aria-invalid={tooLong || undefined}
            className="input-field w-full resize-y"
            data-testid="run-rating-comment"
          />
          <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1 text-xs text-text-muted">
            <span id={`${uid}-h`} className="min-w-0 flex-1 basis-48">
              {labels.commentHint}
            </span>
            <span
              id={`${uid}-n`}
              className={tooLong ? "font-medium text-danger-text" : undefined}
              data-testid="run-rating-counter"
            >
              {labels.counter.replace("{n}", String(length)).replace("{max}", String(RATING_COMMENT_MAX))}
            </span>
          </div>
          <div className="flex flex-wrap justify-end gap-2">
            <button
              type="button"
              onClick={closeBox}
              className="btn-ghost px-3 py-1.5"
              data-testid="run-rating-close"
            >
              {labels.close}
            </button>
            <button
              type="submit"
              disabled={sending || tooLong || !chosen}
              className="btn-secondary px-3 py-1.5"
              data-testid="run-rating-send"
            >
              <Icon name="send" size={14} />
              {labels.send}
            </button>
          </div>
        </form>
      )}

      {saved && !open && (
        // The button stands outside the live region, which announces only the words.
        <p className="text-xs text-text-muted">
          <span role="status" data-testid="run-rating-thanks">
            {status === "sent" ? `${labels.thanks} ` : ""}
            {labels.removeHint}
          </span>{" "}
          <button
            type="button"
            onClick={editComment}
            className="font-medium text-brand-text underline underline-offset-2 hover:no-underline"
            data-testid="run-rating-edit-comment"
          >
            {saved.comment ? labels.editComment : labels.addComment}
          </button>
        </p>
      )}
      {status === "removed" && (
        <p role="status" className="text-xs text-text-muted" data-testid="run-rating-removed">
          {labels.removed}
        </p>
      )}
      {(status === "failed" || status === "limited") && (
        <p role="alert" className="text-xs text-danger-text" data-testid="run-rating-error">
          {status === "limited" ? labels.limited : labels.failed}
        </p>
      )}
    </div>
  );
}
