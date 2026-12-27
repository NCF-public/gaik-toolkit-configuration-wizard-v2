import { createHash, createHmac } from "node:crypto";
import { normaliseEmail, pseudonymKey } from "@/lib/actor-id";

// The id that owns a user's wizard sessions in wizard_api.
//
// wizard_api keys every session on its owner: the session row, the folder its
// files are kept in, the sandbox Job's labels and the ownership check on each
// request. That key used to be the e-mail address. Now the web app sends
// `o_` + the first 32 hex chars of an HMAC-SHA256 over the lowercased, trimmed
// address instead, so wizard_api, its database and the session folders never
// hold the address.
//
// Where the sign-in service names its accounts (Keycloak, Supabase), the id is
// made of the account's own id instead of the address (`ownerOf`): an address
// can be given to someone else, an account cannot. What an account's address
// held before that moves to it on its first request (`lib/wizard-api-client.ts`).
//
// The key is the one the log pseudonym uses (`lib/actor-id.ts`), with its own
// label, so the owner id and the actor id differ. Changing the key gives every
// user a new owner id, and the sessions under the old ids no longer show up:
// set the key once per deployment and keep it. wizard_api computes the same id
// in `wizard_api/owner_id.py` for its admin commands; a shared test vector
// keeps the two in step.

const DOMAIN = "gaik-wizard-owner-id-v1";
const ACCOUNT_DOMAIN = "gaik-wizard-owner-account-v1";
export const OWNER_ID_PATTERN = /^o_[0-9a-f]{32}$/;

/** Who is signed in, as far as ownership goes. */
export type Owner = {
  email: string;
  /** The account's own id at the sign-in service; the dev login has none. */
  account?: string;
};

/** The owner id of the address `email`: stable per deployment, without the address. */
export function ownerId(email: string): string {
  return digestId(`${DOMAIN}:${normaliseEmail(email)}`);
}

/** The owner id `user`'s sessions are saved under: their account's, else their address's. */
export function ownerOf(user: Owner): string {
  return user.account ? digestId(`${ACCOUNT_DOMAIN}:${user.account}`) : ownerId(user.email);
}

function digestId(input: string): string {
  const key = pseudonymKey();
  const digest = key
    ? createHmac("sha256", key).update(input).digest("hex")
    : createHash("sha256").update(input).digest("hex");
  return `o_${digest.slice(0, 32)}`;
}
