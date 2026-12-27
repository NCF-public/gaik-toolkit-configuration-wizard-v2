"use server";

import { revalidatePath } from "next/cache";
import { logger } from "@/lib/logger";
import { getAdminProfile } from "@/lib/profile";
import { isReference } from "@/lib/upload-review";
import { apiDecideUploadReview, WizardApiError } from "@/lib/wizard-api-client";

export type ReviewState = { error?: "failed" | "decided" };

/** An admin's decision on a refused upload; wizard_api checks the admin again and logs it. */
export async function decideUploadReview(_: ReviewState, form: FormData): Promise<ReviewState> {
  const reference = form.get("reference");
  const decision = form.get("decision");
  if (!(await getAdminProfile()) || !isReference(reference)) return { error: "failed" };
  if (decision !== "allowed" && decision !== "upheld") return { error: "failed" };
  try {
    await apiDecideUploadReview(reference, decision);
  } catch (err) {
    if (err instanceof WizardApiError && (err.status === 404 || err.status === 409)) return { error: "decided" };
    logger.error({ err }, "upload.review failed");
    return { error: "failed" };
  }
  revalidatePath("/settings/refused-files");
  return {};
}
