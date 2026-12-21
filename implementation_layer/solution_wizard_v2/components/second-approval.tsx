"use client";

import { useActionState, useId, useState } from "react";
import { sendForApproval } from "@/app/(app)/sessions/[id]/actions";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { useReviewWaiting } from "@/components/use-review-waiting";
import { MAX_REASON } from "@/lib/approval-reason";
import { NO_REVIEW, type ReviewWaiting } from "@/lib/poc-result-state";
import { GATE_STEPS } from "@/lib/wizard-state-machine";

export type SecondApprovalLabels = {
  send: string;
  sending: string;
  sendNote: string;
  sent: string;
  sentNone: string;
  overrideOwn: string;
  reason: string;
  override: string;
  approving: string;
  /** Ticked to send Gate 3 with the run's waiting items left undecided. */
  leaveWaiting: string;
  errors: Record<string, string>;
};

/**
 * The maker's side of a gate that a second person approves: send it, wait, or
 * as an admin whose gate has no approver approve it with a written reason.
 */
export function SecondApproval({
  sessionId,
  gateStep,
  state,
  blocked: pageBlocked,
  review = NO_REVIEW,
  labels,
}: {
  sessionId: string;
  gateStep: number;
  /** "open": not sent yet; "sent": waits; "unattended": sent, and nobody can approve it;
   *  "override": nobody else can approve it, and the maker is an admin. */
  state: "open" | "sent" | "unattended" | "override";
  /** The gate lacks what it needs, or the test result is an earlier package's. */
  blocked: boolean;
  /** As the page read it: the items of the test run that wait for a person's decision. */
  review?: ReviewWaiting;
  labels: SecondApprovalLabels;
}) {
  const [result, submit] = useActionState(sendForApproval, { error: null });
  const [reason, setReason] = useState("");
  const id = useId();
  const tabWaiting = useReviewWaiting(sessionId, review).waiting;
  const waiting = gateStep === GATE_STEPS[2] ? tabWaiting : 0;
  const [leave, setLeave] = useState(false);
  // The tick is on the number it was made on: a run that leaves another asks again.
  const [tickedOn, setTickedOn] = useState(waiting);
  if (tickedOn !== waiting) {
    setTickedOn(waiting);
    setLeave(false);
  }
  const blocked = pageBlocked || (waiting > 0 && !leave);
  const error = result.error ? (labels.errors[result.error] ?? labels.errors.failed) : null;
  const hidden = (
    <>
      <input type="hidden" name="id" value={sessionId} />
      <input type="hidden" name="step" value={gateStep} />
      {waiting > 0 && (
        <label className="flex basis-full items-center gap-2 text-sm text-text-secondary">
          <input
            type="checkbox"
            name="accept_waiting"
            value={waiting}
            checked={leave}
            onChange={(e) => setLeave(e.target.checked)}
          />
          {labels.leaveWaiting}
        </label>
      )}
    </>
  );
  const alert = error && (
    <p role="alert" className="basis-full text-sm text-danger-text">
      {error}
    </p>
  );
  if (state === "sent" || state === "unattended") {
    return (
      <p role="status" data-testid="approval-sent" className="min-w-0 flex-1 basis-64 text-sm text-text-secondary @5xl:order-1">
        {state === "sent" ? labels.sent : labels.sentNone}
      </p>
    );
  }
  if (state === "override") {
    return (
      <form action={submit} data-testid="override-own" className="flex min-w-0 flex-1 basis-full flex-wrap items-end gap-2 @5xl:order-3">
        {hidden}
        <p className="basis-full text-sm text-text-secondary">{labels.overrideOwn}</p>
        <div className="min-w-0 flex-1 basis-64">
          <label htmlFor={id} className="field-label">
            {labels.reason}
          </label>
          <input
            id={id}
            name="reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={MAX_REASON}
            required
            autoComplete="off"
            className="input-field"
          />
        </div>
        <PendingSubmitButton label={labels.override} pendingLabel={labels.approving} disabled={blocked} icon="check" className="btn-brand" />
        {alert}
      </form>
    );
  }
  return (
    <form action={submit} title={labels.sendNote} className="flex min-w-0 flex-1 flex-wrap items-center justify-end gap-2 @5xl:order-3">
      {hidden}
      <p id={id} className="sr-only text-xs text-text-muted @3xl:not-sr-only @3xl:flex-1">
        {labels.sendNote}
      </p>
      <PendingSubmitButton
        label={labels.send}
        pendingLabel={labels.sending}
        disabled={blocked}
        icon="send"
        describedBy={id}
        className="btn-brand whitespace-nowrap font-semibold"
      />
      {alert}
    </form>
  );
}
