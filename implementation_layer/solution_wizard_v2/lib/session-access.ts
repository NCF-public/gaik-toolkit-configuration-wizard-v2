import { getCurrentUser } from "@/lib/current-user";
import { claimLegacySessions, getSession, lookUpSession, sessionOwnerFor, type WizardSession } from "@/lib/sessions";
import { audit } from "@/lib/audit";
import { wizardApiEnabled } from "@/lib/wizard-api-client";

/**
 * Load a session only if it belongs to the signed-in user (US-S1-01 isolation).
 * `email` is the signed-in user's address; wizard_api keeps sessions under its owner
 * id (`lib/owner-id.ts`). Returns undefined when missing or owned by another user.
 */
export async function getSessionForUser(
  sessionId: string,
  email: string,
): Promise<WizardSession | undefined> {
  const session = await openSessionForUser(sessionId, email);
  return session === "unavailable" ? undefined : session;
}

/**
 * `getSessionForUser` for a page, which must not call a session missing while
 * wizard_api does not answer: then it is "unavailable".
 */
export async function openSessionForUser(
  sessionId: string,
  email: string,
): Promise<WizardSession | undefined | "unavailable"> {
  await claimLegacySessions(email);
  const session = await lookUpSession(sessionId);
  if (!session || session === "unavailable") return session;
  if (session.userId !== sessionOwnerFor(email)) {
    // The meaningful security case: an authenticated user reaching for a
    // session that isn't theirs, not just "not logged in" (see
    // requireOwnedSession, which doesn't audit that path — it's the default
    // anonymous-visitor case, not an access-control violation).
    audit("auth.denied", {
      actor: email,
      resource: { type: "session", id: sessionId },
      outcome: "denied",
      reason: "not_owner",
    });
    return undefined;
  }
  return session;
}

/**
 * A session the signed-in user may read: their own, or one that awaits their
 * approval. Whether another user's does is wizard_api's to say: it answers such
 * a read for an approver only (wizard_api/ownership.py), and the mock store,
 * which asks nobody, has no approvers.
 */
export async function requireReadableSession(
  sessionId: string,
): Promise<{ user: { email: string }; session: WizardSession } | null> {
  if (!wizardApiEnabled()) return requireOwnedSession(sessionId);
  const user = await getCurrentUser();
  const session = user ? await getSession(sessionId) : undefined;
  if (!user || !session) return null;
  // Besides wizard_api's own check: another user's session is here only while a
  // gate of it awaits an approval.
  if (session.userId !== sessionOwnerFor(user.email) && !session.approval?.request) return null;
  return { user, session };
}

/** Current user + owned session, or null if denied. */
export async function requireOwnedSession(
  sessionId: string,
): Promise<{ user: { email: string }; session: WizardSession } | null> {
  const user = await getCurrentUser();
  if (!user) return null;
  const session = await getSessionForUser(sessionId, user.email);
  if (!session) return null;
  return { user, session };
}
