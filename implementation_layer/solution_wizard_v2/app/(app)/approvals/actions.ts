"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { getCurrentUser } from "@/lib/current-user";
import { MIN_REASON } from "@/lib/approval-reason";
import { approvalError } from "@/lib/gate-approval";
import { apiApprove } from "@/lib/wizard-api-client";

/**
 * Approves another user's gate, as an approver or with an admin's override.
 * wizard_api decides who may, and refuses a session that has changed since it
 * was read (the fingerprint of what the page showed).
 */
export async function approveGateOf(
  _previous: { error: string | null },
  formData: FormData,
): Promise<{ error: string | null }> {
  if (!(await getCurrentUser())) redirect("/login");
  const reason = formData.has("reason") ? String(formData.get("reason")).trim() : undefined;
  if (reason !== undefined && reason.length < MIN_REASON) return { error: "reason_required" };
  try {
    await apiApprove({
      session_id: String(formData.get("id") ?? ""),
      gate: Number(formData.get("gate")),
      fingerprint: String(formData.get("fingerprint") ?? ""),
      ...(reason === undefined ? {} : { reason }),
    });
  } catch (err) {
    return { error: approvalError(err) };
  }
  revalidatePath("/", "layout");
  redirect("/approvals");
}
