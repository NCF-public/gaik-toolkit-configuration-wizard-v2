import { createCipheriv, createDecipheriv, hkdfSync, randomBytes } from "node:crypto";
import { pseudonymKey } from "@/lib/actor-id";
import { ownerId } from "@/lib/owner-id";
import {
  accountProblem,
  isProviderId,
  type Harness,
  type OwnAccount,
  type OwnKeySummary,
  type ProviderId,
} from "@/lib/providers";

// A user's own model account (lib/providers.ts): the provider, its API key, and the
// model and harness the user chose. Their chat messages carry it to wizard_api
// (accountHeaders) so that the agent runs on their own account.
//
// The browser keeps the key in an HttpOnly cookie, sealed with AES-256-GCM under
// a key derived from this server's secret (the one `lib/actor-id.ts` uses) and
// bound to the user's owner id: page scripts cannot read it, a copy of the
// cookie jar does not give the key away, and another account's request cannot
// open it. The server opens it only to pass it on, and never logs it.

// The name is from when only an Anthropic key could be kept; it stays, so that a
// sign-out removes a key kept before.
export const OWN_KEY_COOKIE = "wizard_anthropic_key";
/** How long the browser keeps the key: 30 days from the last time it was saved. */
export const OWN_KEY_MAX_AGE_S = 30 * 24 * 60 * 60;
/** The form of an Anthropic API key, the one kind a v1 cookie holds. */
export const OWN_KEY_FORMAT = /^sk-ant-[A-Za-z0-9_-]{20,250}$/;

// v1 sealed an Anthropic key alone; v2 seals the account as JSON. Both open.
const VERSION = "v2";
const V1 = "v1";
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

/** The cookie value that keeps `account` for `email`'s account. */
export function sealOwnKey(account: OwnAccount, email: string): string {
  const iv = randomBytes(IV_BYTES);
  const cipher = createCipheriv("aes-256-gcm", sealingKey(), iv);
  cipher.setAAD(Buffer.from(ownerId(email), "utf8"));
  const plain = JSON.stringify({
    p: account.provider,
    k: account.key,
    h: account.harness,
    ...(account.model ? { m: account.model } : {}),
    ...(account.resource ? { r: account.resource } : {}),
  });
  const body = Buffer.concat([cipher.update(plain, "utf8"), cipher.final()]);
  return `${VERSION}.${Buffer.concat([iv, body, cipher.getAuthTag()]).toString("base64url")}`;
}

function unseal(sealed: string, prefix: string, email: string): string {
  const raw = Buffer.from(sealed.slice(prefix.length + 1), "base64url");
  if (raw.length <= IV_BYTES + TAG_BYTES) throw new Error("short");
  const decipher = createDecipheriv("aes-256-gcm", sealingKey(), raw.subarray(0, IV_BYTES));
  decipher.setAAD(Buffer.from(ownerId(email), "utf8"));
  decipher.setAuthTag(raw.subarray(raw.length - TAG_BYTES));
  return Buffer.concat([
    decipher.update(raw.subarray(IV_BYTES, raw.length - TAG_BYTES)),
    decipher.final(),
  ]).toString("utf8");
}

function asAccount(value: unknown): OwnAccount | null {
  if (!value || typeof value !== "object") return null;
  const { p, k, h, m, r } = value as Record<string, unknown>;
  if (!isProviderId(p) || typeof k !== "string") return null;
  if (h !== "claude-code" && h !== "opencode") return null;
  if ((m !== undefined && typeof m !== "string") || (r !== undefined && typeof r !== "string")) return null;
  const account: OwnAccount = {
    provider: p as ProviderId,
    key: k,
    harness: h as Harness,
    ...(m ? { model: m as string } : {}),
    ...(r ? { resource: r as string } : {}),
  };
  return accountProblem(account) ? null : account;
}

/** The account in a cookie value, or null when it is absent, altered, sealed for
 *  another account or under another secret. A v1 cookie holds an Anthropic key. */
export function openOwnKey(sealed: string | undefined, email: string): OwnAccount | null {
  try {
    if (sealed?.startsWith(`${VERSION}.`)) {
      return asAccount(JSON.parse(unseal(sealed, VERSION, email)));
    }
    if (sealed?.startsWith(`${V1}.`)) {
      const key = unseal(sealed, V1, email);
      return OWN_KEY_FORMAT.test(key) ? { provider: "anthropic", key, harness: "claude-code" } : null;
    }
  } catch {
    // altered, another account's, another secret's, or not JSON
  }
  return null;
}

/** The signed-in user's own account from this request's cookie, or null. */
export async function readOwnKey(email: string): Promise<OwnAccount | null> {
  // Lazy import: the sealing above is also used where no request exists (tests).
  const { cookies } = await import("next/headers");
  return openOwnKey((await cookies()).get(OWN_KEY_COOKIE)?.value, email);
}

/** What the page gets of a user's own account: never the key, only its end. */
export function ownKeySummary(account: OwnAccount): OwnKeySummary {
  return {
    provider: account.provider,
    tail: ownKeyTail(account.key),
    harness: account.harness,
    ...(account.model ? { model: account.model } : {}),
  };
}

/** What the page shows of a key: its last four characters. */
export function ownKeyTail(key: string): string {
  return key.slice(-4);
}
