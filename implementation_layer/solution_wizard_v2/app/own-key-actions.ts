"use server";

import { cookies } from "next/headers";
import { revalidatePath } from "next/cache";
import { getCurrentUser } from "@/lib/current-user";
import { audit } from "@/lib/audit";
import { getIncomingTraceId } from "@/lib/request-context";
import { checkOwnKey } from "@/lib/own-key-check";
import { OWN_KEY_COOKIE, OWN_KEY_FORMAT, OWN_KEY_MAX_AGE_S, sealOwnKey } from "@/lib/own-key";

export type OwnKeyState = {
  error: "format" | "refused" | "unreachable" | "signedOut" | null;
  /** The key is kept (or removed); the dialog that asked closes. */
  saved?: true;
};

/**
 * Keeps the user's own Anthropic API key in this browser, once Anthropic has
 * accepted it. The key is never logged, echoed back or stored on the server.
 */
export async function saveOwnKey(_previous: OwnKeyState, formData: FormData): Promise<OwnKeyState> {
  const user = await getCurrentUser();
  if (!user) return { error: "signedOut" };

  const key = String(formData.get("key") ?? "").trim();
  if (!OWN_KEY_FORMAT.test(key)) return { error: "format" };

  const verdict = await checkOwnKey(key);
  audit("ownkey.save", {
    actor: user.email,
    outcome: verdict === "ok" ? "success" : verdict === "refused" ? "denied" : "error",
    traceId: await getIncomingTraceId(),
  });
  if (verdict !== "ok") return { error: verdict };

  (await cookies()).set(OWN_KEY_COOKIE, sealOwnKey(key, user.email), {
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
