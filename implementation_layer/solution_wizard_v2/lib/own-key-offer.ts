// Whether the account menu and the settings page offer the user's own API key.
// wizard_api decides it by the user's usage tier (POST /me, `own_key.allowed`)
// and refuses a message on a key from anyone else; this only keeps the page from
// offering what would be refused.

export function ownKeyOffered(
  profile: { own_key: { allowed: boolean } } | null,
  apiEnabled: boolean,
  keptKey: boolean,
): boolean {
  // A key kept from before can always be changed or removed.
  if (keptKey) return true;
  if (profile) return profile.own_key.allowed;
  // Without wizard_api (local mock data) there are no tiers; with it, a profile
  // that could not be read offers nothing.
  return !apiEnabled;
}
