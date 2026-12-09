import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { OWN_KEY_FORMAT, openOwnKey, ownKeyAvailable, ownKeyTail, sealOwnKey } from "@/lib/own-key";

// A made-up key of the right form; never a real one.
const KEY = "sk-ant-api03-Abc_def-0123456789abcdefghijXYZ9";
const ALICE = "alice@example.test";

beforeEach(() => {
  vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-one");
  vi.stubEnv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "");
});
afterEach(() => vi.unstubAllEnvs());

describe("the sealed own key", () => {
  it("opens for the account it was sealed for", () => {
    expect(openOwnKey(sealOwnKey(KEY, ALICE), ALICE)).toBe(KEY);
  });

  it("opens for the same account however its address is written", () => {
    expect(openOwnKey(sealOwnKey(KEY, ALICE), "  Alice@Example.test ")).toBe(KEY);
  });

  it("does not contain the key, and differs each time it is sealed", () => {
    const one = sealOwnKey(KEY, ALICE);
    const two = sealOwnKey(KEY, ALICE);
    expect(one).not.toContain("sk-ant");
    expect(one).not.toBe(two);
  });

  it("does not open for another account", () => {
    expect(openOwnKey(sealOwnKey(KEY, ALICE), "bob@example.test")).toBeNull();
  });

  it("does not open under another server secret", () => {
    const sealed = sealOwnKey(KEY, ALICE);
    vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-two");
    expect(openOwnKey(sealed, ALICE)).toBeNull();
  });

  it("does not open once altered", () => {
    const sealed = sealOwnKey(KEY, ALICE);
    const body = Buffer.from(sealed.slice(3), "base64url");
    body[20] ^= 1;
    expect(openOwnKey(`v1.${body.toString("base64url")}`, ALICE)).toBeNull();
  });

  it.each([undefined, "", "v1.", "v1.AAAA", "v2.abc", KEY, "not a cookie"])(
    "reads %j as no key",
    (value) => {
      expect(openOwnKey(value, ALICE)).toBeNull();
    },
  );

  it("shows only the key's last four characters", () => {
    expect(ownKeyTail(KEY)).toBe("XYZ9");
  });
});

describe("a server without its secret", () => {
  beforeEach(() => vi.stubEnv("WIZARD_PSEUDONYM_KEY", ""));

  it("in local dev seals with one key for the process, which every copy of this module uses", async () => {
    const sealed = sealOwnKey(KEY, ALICE);
    vi.resetModules();
    const again = await import("@/lib/own-key");

    expect(ownKeyAvailable()).toBe(true);
    expect(again.openOwnKey(sealed, ALICE)).toBe(KEY);
  });

  it("in a production build keeps no key", () => {
    vi.stubEnv("NODE_ENV", "production");

    expect(ownKeyAvailable()).toBe(false);
    expect(() => sealOwnKey(KEY, ALICE)).toThrow();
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
