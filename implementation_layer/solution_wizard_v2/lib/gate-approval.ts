import { WizardApiError } from "@/lib/wizard-api-client";

/** The shortest reason wizard_api takes for an override (services/gate_approval.py). */
export const MIN_REASON = 5;
export const MAX_REASON = 500;

/** Why an approval or a request for one did not go through, as a code the pages have words for. */
export function approvalError(err: unknown): string {
  if (!(err instanceof WizardApiError)) return "failed";
  if (err.code === "agent_busy" || err.code === "gate_not_ready") return err.code;
  if (err.code === "reason_required") return "reason_required";
  // Decided, changed or taken back meanwhile: the page shows what is there now.
  return err.status === 404 || err.status === 409 ? "changed" : "failed";
}
