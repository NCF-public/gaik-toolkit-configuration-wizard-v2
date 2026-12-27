import { cache } from "react";
import { getCurrentUser } from "@/lib/current-user";
import { logger } from "@/lib/logger";
import { apiSignIn, wizardApiEnabled, type ApiProfile } from "@/lib/wizard-api-client";

/**
 * What the signed-in user's usage tier gives them, as wizard_api says it; null
 * without wizard_api (local mock data) or when it could not be read. The pages
 * then leave the choices out: wizard_api applies its defaults, and refuses what
 * the tier does not allow whatever a page offered.
 */
export const getProfile = cache(async (): Promise<ApiProfile | null> => {
  const user = await getCurrentUser();
  if (!user || !wizardApiEnabled()) return null;
  try {
    return await apiSignIn(user.email);
  } catch (err) {
    logger.error({ err }, "profile.read failed");
    return null;
  }
});

/** The profile of an admin, or null for anyone else. */
export async function getAdminProfile(): Promise<ApiProfile | null> {
  const profile = await getProfile();
  return profile?.admin ? profile : null;
}
