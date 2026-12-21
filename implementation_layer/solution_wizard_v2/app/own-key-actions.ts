"use server";

import { cookies } from "next/headers";
import { revalidatePath } from "next/cache";
import { getCurrentUser } from "@/lib/current-user";
import { audit } from "@/lib/audit";
import { getIncomingTraceId } from "@/lib/request-context";
import { accountKey } from "@/lib/login-throttle";
import { checkOwnKey, ownKeyRefusals } from "@/lib/own-key-check";
import { OWN_KEY_COOKIE, OWN_KEY_MAX_AGE_S, ownKeyAvailable, sealOwnKey } from "@/lib/own-key";
import { getProfile } from "@/lib/profile";
import { ownKeyOffered } from "@/lib/own-key-offer";
import {
  accountProblem,
  defaultHarness,
  isProviderId,
  type OwnAccount,
} from "@/lib/providers";
import { getAgentHarnesses, wizardApiEnabled } from "@/lib/wizard-api-client";

export type OwnKeyState = {
  error:
    | "format"
    | "model"
    | "resource"
    | "harness"
    | "refused"
    | "unreachable"
    | "throttled"
    | "unavailable"
    | "signedOut"
    | null;
  /** The key is kept (or removed); the dialog that asked closes. */
  saved?: true;
};

function field(formData: FormData, name: string): string | undefined {
  const value = String(formData.get(name) ?? "").trim();
  return value || undefined;
}

/** The account the form describes; its form is checked by accountProblem. */
function accountFrom(formData: FormData): OwnAccount | null {
  const provider = field(formData, "provider") ?? "anthropic";
  if (!isProviderId(provider)) return null;
  const harness = field(formData, "harness") ?? defaultHarness(provider);
  return {
    provider,
    key: field(formData, "key") ?? "",
    harness: harness as OwnAccount["harness"],
    ...(field(formData, "model") ? { model: field(formData, "model") } : {}),
    ...(provider === "azure" && field(formData, "resource")
      ? { resource: field(formData, "resource")?.toLowerCase() }
      : {}),
  };
}

/**
 * Keeps the user's own model account in this browser, once its provider has
 * accepted the key. The key is never logged, echoed back or stored on the server.
 */
export async function saveOwnKey(_previous: OwnKeyState, formData: FormData): Promise<OwnKeyState> {
  const user = await getCurrentUser();
  if (!user) return { error: "signedOut" };
  if (!ownKeyAvailable()) return { error: "unavailable" };
  // Only a tier with an own key may keep one; wizard_api refuses a message on
  // one from anyone else as well. Without wizard_api (mock data) there is no tier.
  if (!ownKeyOffered(await getProfile(), wizardApiEnabled(), false)) return { error: "unavailable" };

  const account = accountFrom(formData);
  if (!account) return { error: "format" };
  const problem = accountProblem(account);
  if (problem) return { error: problem };
  // The api must name the account's harness: an older api takes no own key at
  // all, and one without OpenCode takes none for it.
  const harnesses = await getAgentHarnesses({ fresh: true });
  if (!harnesses.includes(account.harness)) {
    return { error: account.harness === "opencode" && harnesses.length ? "harness" : "unavailable" };
  }

  const refusals = ownKeyRefusals();
  const who = accountKey(user.email);
  const traceId = await getIncomingTraceId();
  if (refusals.isBlocked(who)) {
    audit("ownkey.save", { actor: user.email, outcome: "denied", reason: "throttled", traceId });
    return { error: "throttled" };
  }

  const verdict = await checkOwnKey(account);
  if (verdict === "refused") refusals.recordFailure(who);
  audit("ownkey.save", {
    actor: user.email,
    outcome: verdict === "ok" ? "success" : verdict === "refused" ? "denied" : "error",
    provider: account.provider,
    traceId,
  });
  if (verdict !== "ok") return { error: verdict };

  (await cookies()).set(OWN_KEY_COOKIE, sealOwnKey(account, user.email), {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    maxAge: OWN_KEY_MAX_AGE_S,
    path: "/",
  });
  // The account menu shows which key is in use on every page.
  revalidatePath("/", "layout");
  return { error: null, saved: true };
}

/** Forgets the key: the next message runs on the service's own model account. */
export async function removeOwnKey(): Promise<OwnKeyState> {
  const user = await getCurrentUser();
  (await cookies()).delete(OWN_KEY_COOKIE);
  if (user) {
    audit("ownkey.remove", {
      actor: user.email,
      outcome: "success",
      traceId: await getIncomingTraceId(),
    });
  }
  revalidatePath("/", "layout");
  return { error: null, saved: true };
}
