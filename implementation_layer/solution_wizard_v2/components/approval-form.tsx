"use client";

import { useActionState, useState } from "react";
import { approveGateOf } from "@/app/(app)/approvals/actions";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { MAX_REASON } from "@/lib/approval-reason";

/** The approver's decision, with the reason an admin's override needs. */
export function ApprovalForm({
  sessionId,
  gate,
  fingerprint,
  override,
  labels,
}: {
  sessionId: string;
  gate: number;
  /** What the page shows: an approval of anything else is refused. */
  fingerprint: string;
  override: boolean;
  labels: {
    approve: string;
    approving: string;
    override: string;
    overrideTitle: string;
    reason: string;
    errors: Record<string, string>;
  };
}) {
  const [result, submit] = useActionState(approveGateOf, { error: null });
  const [reason, setReason] = useState("");
  return (
    <form action={submit} data-testid="approval-form" className="flex flex-wrap items-end justify-end gap-x-3 gap-y-2">
      <input type="hidden" name="id" value={sessionId} />
      <input type="hidden" name="gate" value={gate} />
      <input type="hidden" name="fingerprint" value={fingerprint} />
      {override && (
        <div className="min-w-0 flex-1 basis-72">
          <p className="mb-2 text-sm text-text-secondary">{labels.overrideTitle}</p>
          <label htmlFor="override-reason" className="field-label">
            {labels.reason}
          </label>
          <input
            id="override-reason"
            name="reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={MAX_REASON}
            required
            autoComplete="off"
            className="input-field"
          />
        </div>
      )}
      <PendingSubmitButton
        label={override ? labels.override : labels.approve}
        pendingLabel={labels.approving}
        icon="check"
        className="btn-brand whitespace-nowrap font-semibold"
      />
      {result.error && (
        <p role="alert" className="basis-full text-sm text-danger-text">
          {labels.errors[result.error] ?? labels.errors.failed}
        </p>
      )}
    </form>
  );
}
