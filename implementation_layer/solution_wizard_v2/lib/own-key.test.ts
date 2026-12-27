import { createCipheriv, hkdfSync, randomBytes } from "node:crypto";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  OWN_KEY_FORMAT,
  openOwnKey,
  ownKeyAvailable,
  ownKeySummary,
  ownKeyTail,
  sealOwnKey,
} from "@/lib/own-key";
import { ownerOf, type Owner } from "@/lib/owner-id";
import type { OwnAccount } from "@/lib/providers";

// A made-up key of the right form; never a real one.
const KEY = "sk-ant-api03-Abc_def-0123456789abcdefghijXYZ9";
const ALICE = { email: "alice@example.test" };
const ACCOUNT: OwnAccount = { provider: "anthropic", key: KEY, harness: "claude-code" };

/** A cookie as the first version sealed it: the Anthropic key alone. */
function sealedV1(key: string, user: Owner, secret = "secret-one"): string {
  const sealing = Buffer.from(hkdfSync("sha256", Buffer.from(secret), Buffer.alloc(0), "gaik-wizard-own-key-v1", 32));
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", sealing, iv);
  cipher.setAAD(Buffer.from(ownerOf(user), "utf8"));
  const body = Buffer.concat([cipher.update(key, "utf8"), cipher.final()]);
  return `v1.${Buffer.concat([iv, body, cipher.getAuthTag()]).toString("base64url")}`;
}

beforeEach(() => {
  vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-one");
  vi.stubEnv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "");
});
afterEach(() => vi.unstubAllEnvs());

describe("the sealed own key", () => {
  it("opens for the account it was sealed for", () => {
    expect(openOwnKey(sealOwnKey(ACCOUNT, ALICE), ALICE)).toEqual(ACCOUNT);
  });

  it("keeps the provider, model, harness and Azure resource", () => {
    const azure: OwnAccount = {
      provider: "azure",
      key: "a".repeat(32),
      harness: "opencode",
      model: "my-deployment",
      resource: "my-resource",
    };
    expect(openOwnKey(sealOwnKey(azure, ALICE), ALICE)).toEqual(azure);
  });

  it("opens a key kept before, as an Anthropic key on Claude Code", () => {
    expect(openOwnKey(sealedV1(KEY, ALICE), ALICE)).toEqual(ACCOUNT);
    expect(openOwnKey(sealedV1(KEY, { email: "bob@example.test" }), ALICE)).toBeNull();
    expect(openOwnKey(sealedV1("sk-proj-" + "x".repeat(30), ALICE), ALICE)).toBeNull();
  });

  it("opens for the same account however its address is written", () => {
    expect(openOwnKey(sealOwnKey(ACCOUNT, ALICE), { email: "  Alice@Example.test " })).toEqual(ACCOUNT);
  });

  it("does not open for another account that has the same address", () => {
    const first = { ...ALICE, account: "account-1" };
    expect(openOwnKey(sealOwnKey(ACCOUNT, first), { ...first })).toEqual(ACCOUNT);
    expect(openOwnKey(sealOwnKey(ACCOUNT, first), { ...ALICE, account: "account-2" })).toBeNull();
    expect(openOwnKey(sealOwnKey(ACCOUNT, ALICE), first)).toBeNull();
  });

  it("does not contain the key, and differs each time it is sealed", () => {
    const one = sealOwnKey(ACCOUNT, ALICE);
    const two = sealOwnKey(ACCOUNT, ALICE);
    expect(one).not.toContain("sk-ant");
    expect(one).not.toBe(two);
  });

  it("does not open for another account", () => {
    expect(openOwnKey(sealOwnKey(ACCOUNT, ALICE), { email: "bob@example.test" })).toBeNull();
  });

  it("does not open under another server secret", () => {
    const sealed = sealOwnKey(ACCOUNT, ALICE);
    vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-two");
    expect(openOwnKey(sealed, ALICE)).toBeNull();
  });

  it("does not open once altered", () => {
    const sealed = sealOwnKey(ACCOUNT, ALICE);
    const body = Buffer.from(sealed.slice(3), "base64url");
    body[20] ^= 1;
    expect(openOwnKey(`v2.${body.toString("base64url")}`, ALICE)).toBeNull();
  });

  it.each([undefined, "", "v1.", "v1.AAAA", "v2.abc", KEY, "not a cookie"])(
    "reads %j as no key",
    (value) => {
      expect(openOwnKey(value, ALICE)).toBeNull();
    },
  );

  it("shows only the key's last four characters", () => {
    expect(ownKeyTail(KEY)).toBe("XYZ9");
    expect(JSON.stringify(ownKeySummary(ACCOUNT))).not.toContain(KEY.slice(0, -4));
  });
});

describe("a server without its secret", () => {
  beforeEach(() => vi.stubEnv("WIZARD_PSEUDONYM_KEY", ""));

  it("in local dev seals with one key for the process, which every copy of this module uses", async () => {
    const sealed = sealOwnKey(ACCOUNT, ALICE);
    vi.resetModules();
    const again = await import("@/lib/own-key");

    expect(ownKeyAvailable()).toBe(true);
    expect(again.openOwnKey(sealed, ALICE)).toEqual(ACCOUNT);
  });

  it("in a production build keeps no key", () => {
    vi.stubEnv("NODE_ENV", "production");

    expect(ownKeyAvailable()).toBe(false);
    expect(() => sealOwnKey(ACCOUNT, ALICE)).toThrow();
    expect(openOwnKey("v1.AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", ALICE)).toBeNull();
  });
});

describe("the form of an Anthropic API key", () => {
  it.each([KEY, "sk-ant-admin01-" + "x".repeat(40)])("takes %s", (key) => {
    expect(OWN_KEY_FORMAT.test(key)).toBe(true);
  });

  it.each(["", "sk-ant-short", "sk-proj-" + "x".repeat(40), `${KEY} `, `${KEY}\nX-Other: 1`, "sk-ant-" + "x".repeat(251)])(
    "refuses %j",
    (key) => {
      expect(OWN_KEY_FORMAT.test(key)).toBe(false);
    },
  );
});
