"use server";

import { revalidatePath } from "next/cache";
import { getCurrentUser } from "@/lib/current-user";
import { audit } from "@/lib/audit";
import { getIncomingTraceId } from "@/lib/request-context";
import { accountKey } from "@/lib/login-throttle";
import { checkOwnKey, ownKeyRefusals } from "@/lib/own-key-check";
import { logger } from "@/lib/logger";
import { OWN_KEY_FORMAT } from "@/lib/own-key";
import { getProfile } from "@/lib/profile";
import { apiRemoveOwnKey, apiSaveOwnKey } from "@/lib/wizard-api-client";

export type OwnKeyState = {
  error: "format" | "refused" | "unreachable" | "throttled" | "unavailable" | "signedOut" | null;
  /** The key is kept (or removed); the dialog that asked closes. */
  saved?: true;
};

/**
 * Keeps the user's own Anthropic API key, once Anthropic has accepted it:
 * wizard_api stores it encrypted. The key is never logged or echoed back.
 */
export async function saveOwnKey(_previous: OwnKeyState, formData: FormData): Promise<OwnKeyState> {
  const user = await getCurrentUser();
  if (!user) return { error: "signedOut" };
  const own = (await getProfile())?.own_key;
  if (!own?.allowed || !own.can_be_stored) return { error: "unavailable" };

  const key = String(formData.get("key") ?? "").trim();
  if (!OWN_KEY_FORMAT.test(key)) return { error: "format" };

  const refusals = ownKeyRefusals();
  const account = accountKey(user.email);
  const traceId = await getIncomingTraceId();
  if (refusals.isBlocked(account)) {
    audit("ownkey.save", { actor: user.email, outcome: "denied", reason: "throttled", traceId });
    return { error: "throttled" };
  }

  const verdict = await checkOwnKey(key);
  if (verdict !== "ok") {
    if (verdict === "refused") refusals.recordFailure(account);
    audit("ownkey.save", {
      actor: user.email,
      outcome: verdict === "refused" ? "denied" : "error",
      traceId,
    });
    return { error: verdict };
  }

  try {
    await apiSaveOwnKey(key);
  } catch (err) {
    logger.error({ traceId, err }, "ownkey.save failed");
    audit("ownkey.save", { actor: user.email, outcome: "error", traceId });
    return { error: "unavailable" };
  }
  audit("ownkey.save", { actor: user.email, outcome: "success", traceId });
  // The account menu shows which key is in use on every page.
  revalidatePath("/", "layout");
  return { error: null, saved: true };
}

/** Forgets the key: the next message runs on the organisation's model account. */
export async function removeOwnKey(): Promise<OwnKeyState> {
  const user = await getCurrentUser();
  if (!user) return { error: "signedOut" };
  const traceId = await getIncomingTraceId();
  try {
    await apiRemoveOwnKey();
  } catch (err) {
    logger.error({ traceId, err }, "ownkey.remove failed");
    return { error: "unavailable" };
  }
  audit("ownkey.remove", { actor: user.email, outcome: "success", traceId });
  revalidatePath("/", "layout");
  return { error: null, saved: true };
}
