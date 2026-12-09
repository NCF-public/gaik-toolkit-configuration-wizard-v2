import { createCipheriv, createDecipheriv, hkdfSync, randomBytes } from "node:crypto";
import { pseudonymKey } from "@/lib/actor-id";
import { ownerId } from "@/lib/owner-id";

// A user's own Anthropic API key, which their chat messages carry to wizard_api
// (X-Wizard-Anthropic-Key) so that the agent runs on their own account.
//
// The browser keeps the key in an HttpOnly cookie, sealed with AES-256-GCM under
// a key derived from this server's secret (the one `lib/actor-id.ts` uses) and
// bound to the user's owner id: page scripts cannot read it, a copy of the
// cookie jar does not give the key away, and another account's request cannot
// open it. The server opens it only to pass it on, and never logs it.

export const OWN_KEY_COOKIE = "wizard_anthropic_key";
/** How long the browser keeps the key: 30 days from the last time it was saved. */
export const OWN_KEY_MAX_AGE_S = 30 * 24 * 60 * 60;
/** The form of an Anthropic API key; Anthropic itself is asked before one is kept. */
export const OWN_KEY_FORMAT = /^sk-ant-[A-Za-z0-9_-]{20,250}$/;

const VERSION = "v1";
const IV_BYTES = 12;
const TAG_BYTES = 16;
const INFO = "gaik-wizard-own-key-v1";

// Without a configured secret, local dev seals with a key made for this process:
// a saved key then lasts until the server restarts. It is kept on globalThis,
// because Next.js may load this module once per route bundle, and a key sealed
// by the save action must open in the chat route. A production build has no
// fallback (as `lib/dev-session.ts`): there a key is not kept at all.
const PROCESS_SECRET = Symbol.for("gaik.wizard.ownKeySecret");

/** Whether this server can keep a user's own key: not in a production build without its secret. */
export function ownKeyAvailable(): boolean {
  return pseudonymKey() !== null || process.env.NODE_ENV !== "production";
}

function sealingKey(): Buffer {
  const secret = pseudonymKey();
  if (!secret && process.env.NODE_ENV === "production") {
    throw new Error("WIZARD_PSEUDONYM_KEY or NEXT_SERVER_ACTIONS_ENCRYPTION_KEY is not set");
  }
  const store = globalThis as typeof globalThis & { [PROCESS_SECRET]?: Buffer };
  const material = secret ? Buffer.from(secret, "utf8") : (store[PROCESS_SECRET] ??= randomBytes(32));
  return Buffer.from(hkdfSync("sha256", material, Buffer.alloc(0), INFO, 32));
}

/** The cookie value that keeps `key` for `email`'s account. */
export function sealOwnKey(key: string, email: string): string {
  const iv = randomBytes(IV_BYTES);
  const cipher = createCipheriv("aes-256-gcm", sealingKey(), iv);
  cipher.setAAD(Buffer.from(ownerId(email), "utf8"));
  const body = Buffer.concat([cipher.update(key, "utf8"), cipher.final()]);
  return `${VERSION}.${Buffer.concat([iv, body, cipher.getAuthTag()]).toString("base64url")}`;
}

/** The key in a cookie value, or null when it is absent, altered, sealed for
 *  another account or under another secret. */
export function openOwnKey(sealed: string | undefined, email: string): string | null {
  if (!sealed?.startsWith(`${VERSION}.`)) return null;
  try {
    const raw = Buffer.from(sealed.slice(VERSION.length + 1), "base64url");
    if (raw.length <= IV_BYTES + TAG_BYTES) return null;
    const decipher = createDecipheriv("aes-256-gcm", sealingKey(), raw.subarray(0, IV_BYTES));
    decipher.setAAD(Buffer.from(ownerId(email), "utf8"));
    decipher.setAuthTag(raw.subarray(raw.length - TAG_BYTES));
    const key = Buffer.concat([
      decipher.update(raw.subarray(IV_BYTES, raw.length - TAG_BYTES)),
      decipher.final(),
    ]).toString("utf8");
    return OWN_KEY_FORMAT.test(key) ? key : null;
  } catch {
    return null;
  }
}

/** The signed-in user's own key from this request's cookie, or null. */
export async function readOwnKey(email: string): Promise<string | null> {
  // Lazy import: the sealing above is also used where no request exists (tests).
  const { cookies } = await import("next/headers");
  return openOwnKey((await cookies()).get(OWN_KEY_COOKIE)?.value, email);
}

/** What the page shows of a key: its last four characters. */
export function ownKeyTail(key: string): string {
  return key.slice(-4);
}
