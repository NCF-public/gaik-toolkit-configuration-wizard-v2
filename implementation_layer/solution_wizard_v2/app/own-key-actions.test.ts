import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  user: { email: "alice@example.test" } as { email: string } | null,
  set: vi.fn(),
  delete: vi.fn(),
  check: vi.fn(),
  audit: vi.fn(),
  revalidatePath: vi.fn(),
  harnesses: ["claude-code", "opencode"],
  profile: { own_key: { allowed: true } } as { own_key: { allowed: boolean } } | null,
}));

vi.mock("next/headers", () => ({
  cookies: async () => ({ set: state.set, delete: state.delete, get: () => undefined }),
  headers: async () => ({ get: () => null }),
}));
vi.mock("next/cache", () => ({ revalidatePath: state.revalidatePath }));
vi.mock("@/lib/profile", () => ({ getProfile: async () => state.profile }));
vi.mock("@/lib/current-user", () => ({ getCurrentUser: async () => state.user }));
vi.mock("@/lib/own-key-check", async (actual) => ({
  ...(await actual<typeof import("@/lib/own-key-check")>()),
  checkOwnKey: state.check,
}));
vi.mock("@/lib/audit", () => ({ audit: state.audit }));
vi.mock("@/lib/wizard-api-client", () => ({
  getAgentHarnesses: async () => state.harnesses,
  wizardApiEnabled: () => true,
}));

import { OWN_KEY_COOKIE, OWN_KEY_MAX_AGE_S, openOwnKey } from "@/lib/own-key";
import { resetOwnKeyRefusals } from "@/lib/own-key-check";
import { removeOwnKey, saveOwnKey } from "./own-key-actions";

const KEY = "sk-ant-api03-own-key-for-the-test-000";

function form(key: string, fields: Record<string, string> = {}): FormData {
  const data = new FormData();
  data.set("key", key);
  for (const [name, value] of Object.entries(fields)) data.set(name, value);
  return data;
}

const ANTHROPIC = { provider: "anthropic", key: KEY, harness: "claude-code" };

beforeEach(() => {
  vi.clearAllMocks();
  vi.unstubAllEnvs();
  resetOwnKeyRefusals();
  vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-one");
  state.user = { email: "alice@example.test" };
  state.check.mockResolvedValue("ok");
  state.harnesses = ["claude-code", "opencode"];
  state.profile = { own_key: { allowed: true } };
});

describe("saveOwnKey", () => {
  it("keeps a key Anthropic accepts in a sealed HttpOnly cookie", async () => {
    expect(await saveOwnKey({ error: null }, form(`  ${KEY}  `))).toEqual({ error: null, saved: true });

    expect(state.check).toHaveBeenCalledWith(ANTHROPIC);
    const [name, value, options] = state.set.mock.calls[0];
    expect(name).toBe(OWN_KEY_COOKIE);
    expect(value).not.toContain(KEY);
    expect(openOwnKey(value, { email: "alice@example.test" })).toEqual(ANTHROPIC);
    expect(options).toMatchObject({ httpOnly: true, sameSite: "lax", path: "/", maxAge: OWN_KEY_MAX_AGE_S });
    expect(state.revalidatePath).toHaveBeenCalledWith("/", "layout");
  });

  it.each(["", "sk-ant-short", "sk-proj-0123456789abcdefghijklmnop"])(
    "refuses %j without asking Anthropic",
    async (key) => {
      expect(await saveOwnKey({ error: null }, form(key))).toEqual({ error: "format" });
      expect(state.check).not.toHaveBeenCalled();
      expect(state.set).not.toHaveBeenCalled();
    },
  );

  it.each(["refused", "unreachable"] as const)("keeps nothing when the check says %s", async (verdict) => {
    state.check.mockResolvedValue(verdict);
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: verdict });
    expect(state.set).not.toHaveBeenCalled();
  });

  it("keeps nothing for a user whose usage tier has no own key", async () => {
    state.profile = { own_key: { allowed: false } };

    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "unavailable" });
    expect(state.check).not.toHaveBeenCalled();
    expect(state.set).not.toHaveBeenCalled();
  });

  it("keeps nothing for a caller who is not signed in", async () => {
    state.user = null;
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "signedOut" });
    expect(state.check).not.toHaveBeenCalled();
    expect(state.set).not.toHaveBeenCalled();
  });

  it("after five refused keys asks Anthropic no more for a while, for that account only", async () => {
    state.check.mockResolvedValue("refused");
    for (let i = 0; i < 5; i++) {
      expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "refused" });
    }

    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "throttled" });
    expect(state.check).toHaveBeenCalledTimes(5);

    state.user = { email: "bob@example.test" };
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "refused" });
    expect(state.check).toHaveBeenCalledTimes(6);
  });

  it("does not count an unreachable Anthropic against the account", async () => {
    state.check.mockResolvedValue("unreachable");
    for (let i = 0; i < 6; i++) await saveOwnKey({ error: null }, form(KEY));

    expect(state.check).toHaveBeenCalledTimes(6);
  });

  it("keeps nothing on a production server without its secret", async () => {
    vi.stubEnv("WIZARD_PSEUDONYM_KEY", "");
    vi.stubEnv("NEXT_SERVER_ACTIONS_ENCRYPTION_KEY", "");
    vi.stubEnv("NODE_ENV", "production");

    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "unavailable" });
    expect(state.check).not.toHaveBeenCalled();
    expect(state.set).not.toHaveBeenCalled();
  });

  it("never writes the key into the audit line", async () => {
    await saveOwnKey({ error: null }, form(KEY));
    expect(JSON.stringify(state.audit.mock.calls)).not.toContain("sk-ant");
  });
});

describe("saveOwnKey, another provider", () => {
  const OPENAI = "sk-proj-own-key-for-the-test-0000000";

  it("keeps a key of the provider chosen, with the model named, to run on OpenCode", async () => {
    expect(
      await saveOwnKey({ error: null }, form(OPENAI, { provider: "openai", model: " gpt-6.1-terra " })),
    ).toEqual({ error: null, saved: true });
    const account = { provider: "openai", key: OPENAI, harness: "opencode", model: "gpt-6.1-terra" };
    expect(state.check).toHaveBeenCalledWith(account);
    expect(openOwnKey(state.set.mock.calls[0][1], { email: "alice@example.test" })).toEqual(account);
  });

  it("keeps an Anthropic key on OpenCode when the user chooses it", async () => {
    await saveOwnKey({ error: null }, form(KEY, { provider: "anthropic", harness: "opencode" }));
    expect(openOwnKey(state.set.mock.calls[0][1], { email: "alice@example.test" })?.harness).toBe("opencode");
  });

  it.each([
    [{ provider: "openai" }, KEY.replace("sk-ant-", "sk-ant") + '"', "format"],
    [{ provider: "acme" }, OPENAI, "format"],
    [{ provider: "openai", model: "gpt 6; rm" }, OPENAI, "model"],
    [{ provider: "openai", harness: "claude-code" }, OPENAI, "harness"],
    [{ provider: "azure" }, "a".repeat(32), "resource"],
    [{ provider: "azure", resource: "evil.example.com" }, "a".repeat(32), "resource"],
  ])("refuses %j without asking the provider", async (fields, key, error) => {
    expect(await saveOwnKey({ error: null }, form(key, fields))).toEqual({ error });
    expect(state.check).not.toHaveBeenCalled();
    expect(state.set).not.toHaveBeenCalled();
  });

  it("keeps an Azure deployment with its resource", async () => {
    await saveOwnKey(
      { error: null },
      form("a".repeat(32), { provider: "azure", model: "my-deployment", resource: "HH-AI" }),
    );
    expect(openOwnKey(state.set.mock.calls[0][1], { email: "alice@example.test" })).toMatchObject({
      provider: "azure",
      model: "my-deployment",
      resource: "hh-ai",
    });
  });

  it("keeps no key for OpenCode when the api cannot run it", async () => {
    state.harnesses = ["claude-code"];
    expect(await saveOwnKey({ error: null }, form(OPENAI, { provider: "openai" }))).toEqual({
      error: "harness",
    });
    expect(state.check).not.toHaveBeenCalled();
  });
});

describe("saveOwnKey on an older api", () => {
  it("keeps no key at all when the api names no harness", async () => {
    state.harnesses = [];
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "unavailable" });
    expect(state.check).not.toHaveBeenCalled();
  });
});

describe("removeOwnKey", () => {
  it("forgets the key", async () => {
    expect(await removeOwnKey()).toEqual({ error: null, saved: true });
    expect(state.delete).toHaveBeenCalledWith(OWN_KEY_COOKIE);
    expect(state.revalidatePath).toHaveBeenCalledWith("/", "layout");
  });
});
