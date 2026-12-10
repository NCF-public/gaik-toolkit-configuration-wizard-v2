import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  user: { email: "alice@example.test" } as { email: string } | null,
  set: vi.fn(),
  delete: vi.fn(),
  check: vi.fn(),
  audit: vi.fn(),
  revalidatePath: vi.fn(),
}));

vi.mock("next/headers", () => ({
  cookies: async () => ({ set: state.set, delete: state.delete, get: () => undefined }),
  headers: async () => ({ get: () => null }),
}));
vi.mock("next/cache", () => ({ revalidatePath: state.revalidatePath }));
vi.mock("@/lib/current-user", () => ({ getCurrentUser: async () => state.user }));
vi.mock("@/lib/own-key-check", async (actual) => ({
  ...(await actual<typeof import("@/lib/own-key-check")>()),
  checkOwnKey: state.check,
}));
vi.mock("@/lib/audit", () => ({ audit: state.audit }));

import { OWN_KEY_COOKIE, OWN_KEY_MAX_AGE_S, openOwnKey } from "@/lib/own-key";
import { resetOwnKeyRefusals } from "@/lib/own-key-check";
import { removeOwnKey, saveOwnKey } from "./own-key-actions";

const KEY = "sk-ant-api03-own-key-for-the-test-000";

function form(key: string): FormData {
  const data = new FormData();
  data.set("key", key);
  return data;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.unstubAllEnvs();
  resetOwnKeyRefusals();
  vi.stubEnv("WIZARD_PSEUDONYM_KEY", "secret-one");
  state.user = { email: "alice@example.test" };
  state.check.mockResolvedValue("ok");
});

describe("saveOwnKey", () => {
  it("keeps a key Anthropic accepts in a sealed HttpOnly cookie", async () => {
    expect(await saveOwnKey({ error: null }, form(`  ${KEY}  `))).toEqual({ error: null, saved: true });

    expect(state.check).toHaveBeenCalledWith(KEY);
    const [name, value, options] = state.set.mock.calls[0];
    expect(name).toBe(OWN_KEY_COOKIE);
    expect(value).not.toContain(KEY);
    expect(openOwnKey(value, "alice@example.test")).toBe(KEY);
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

describe("removeOwnKey", () => {
  it("forgets the key", async () => {
    expect(await removeOwnKey()).toEqual({ error: null, saved: true });
    expect(state.delete).toHaveBeenCalledWith(OWN_KEY_COOKIE);
    expect(state.revalidatePath).toHaveBeenCalledWith("/", "layout");
  });
});
