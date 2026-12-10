import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({
  user: { email: "alice@example.test" } as { email: string } | null,
  save: vi.fn(),
  remove: vi.fn(),
  own: { allowed: true, can_be_stored: true, tail: null },
  check: vi.fn(),
  audit: vi.fn(),
  revalidatePath: vi.fn(),
}));

vi.mock("next/headers", () => ({ headers: async () => ({ get: () => null }) }));
vi.mock("@/lib/profile", () => ({ getProfile: async () => ({ own_key: state.own }) }));
vi.mock("@/lib/wizard-api-client", () => ({ apiSaveOwnKey: state.save, apiRemoveOwnKey: state.remove }));
vi.mock("next/cache", () => ({ revalidatePath: state.revalidatePath }));
vi.mock("@/lib/current-user", () => ({ getCurrentUser: async () => state.user }));
vi.mock("@/lib/own-key-check", async (actual) => ({
  ...(await actual<typeof import("@/lib/own-key-check")>()),
  checkOwnKey: state.check,
}));
vi.mock("@/lib/audit", () => ({ audit: state.audit }));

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
  state.own = { allowed: true, can_be_stored: true, tail: null };
  state.save.mockResolvedValue(undefined);
  state.remove.mockResolvedValue(undefined);
  state.user = { email: "alice@example.test" };
  state.check.mockResolvedValue("ok");
});

describe("saveOwnKey", () => {
  it("hands a key Anthropic accepts to wizard_api and never gives it back", async () => {
    const answer = await saveOwnKey({ error: null }, form(`  ${KEY}  `));

    expect(answer).toEqual({ error: null, saved: true });
    expect(state.check).toHaveBeenCalledWith(KEY);
    expect(state.save).toHaveBeenCalledWith(KEY);
    expect(state.revalidatePath).toHaveBeenCalledWith("/", "layout");
  });

  it("says so when wizard_api did not keep it", async () => {
    state.save.mockRejectedValue(new Error("down"));
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "unavailable" });
    expect(state.audit).not.toHaveBeenCalledWith("ownkey.save", expect.objectContaining({ outcome: "success" }));
  });

  it.each(["", "sk-ant-short", "sk-proj-0123456789abcdefghijklmnop"])(
    "refuses %j without asking Anthropic",
    async (key) => {
      expect(await saveOwnKey({ error: null }, form(key))).toEqual({ error: "format" });
      expect(state.check).not.toHaveBeenCalled();
      expect(state.save).not.toHaveBeenCalled();
    },
  );

  it.each(["refused", "unreachable"] as const)("keeps nothing when the check says %s", async (verdict) => {
    state.check.mockResolvedValue(verdict);
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: verdict });
    expect(state.save).not.toHaveBeenCalled();
  });

  it("keeps nothing for a caller who is not signed in", async () => {
    state.user = null;
    expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "signedOut" });
    expect(state.check).not.toHaveBeenCalled();
    expect(state.save).not.toHaveBeenCalled();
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

  it.each([{ allowed: false }, { can_be_stored: false }])(
    "asks Anthropic nothing where the key could not be kept: %j",
    async (own) => {
      state.own = { ...state.own, ...own };
      expect(await saveOwnKey({ error: null }, form(KEY))).toEqual({ error: "unavailable" });
      expect(state.check).not.toHaveBeenCalled();
      expect(state.save).not.toHaveBeenCalled();
    },
  );

  it("never writes the key into the audit line", async () => {
    await saveOwnKey({ error: null }, form(KEY));
    expect(JSON.stringify(state.audit.mock.calls)).not.toContain("sk-ant");
  });
});

describe("removeOwnKey", () => {
  it("forgets the key", async () => {
    expect(await removeOwnKey()).toEqual({ error: null, saved: true });
    expect(state.remove).toHaveBeenCalled();
    expect(state.revalidatePath).toHaveBeenCalledWith("/", "layout");
  });
});
