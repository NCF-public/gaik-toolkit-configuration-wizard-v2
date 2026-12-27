import { beforeEach, describe, expect, it, vi } from "vitest";
import type { WizardApiError as ApiError } from "@/lib/wizard-api-client";

const api = vi.hoisted(() => ({
  apiChangeSettings: vi.fn(),
  apiChangeUser: vi.fn(),
  apiInviteUser: vi.fn(),
  apiRemoveProviderKey: vi.fn(),
  apiRemoveUser: vi.fn(),
  apiSavePreferences: vi.fn(),
  apiSaveProviderKey: vi.fn(),
}));
const state = vi.hoisted(() => ({ admin: true }));

vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));
vi.mock("@/lib/profile", () => {
  const profile = {
    default_model: "claude-sonnet-5-5",
    models: [
      { id: "claude-sonnet-5-5", effort: true },
      { id: "claude-haiku-5-5", effort: false },
    ],
    caps: { given_usd: 10.8 },
    usd_eur_rate: null,
  };
  return {
    getProfile: async () => profile,
    getAdminProfile: async () => (state.admin ? profile : null),
  };
});
vi.mock("@/lib/wizard-api-client", async (actual) => ({
  ...(await actual<typeof import("@/lib/wizard-api-client")>()),
  ...api,
}));

import { WizardApiError } from "@/lib/wizard-api-client";
import { changeUser, inviteUser, removeUser, saveOrganisation, savePreferences, saveProviderKey } from "./settings-actions";

const form = (values: Record<string, string>) => {
  const data = new FormData();
  for (const [name, value] of Object.entries(values)) data.set(name, value);
  return data;
};
const refusal = (status: number, detail: object): ApiError => new WizardApiError(status, "/x", JSON.stringify({ detail }));

beforeEach(() => {
  vi.clearAllMocks();
  state.admin = true;
});

describe("saveOrganisation", () => {
  it("sends only what was changed, in the units wizard_api keeps", async () => {
    const answer = await saveOrganisation({}, form({
      user_cap_usd: "8,5", "was:user_cap_usd": "10", "bound:user_cap_usd": "10.8",
      session_cap_usd: "5", "was:session_cap_usd": "5", "bound:session_cap_usd": "5.4",
      cost_warn_ratio: "70", "was:cost_warn_ratio": "80",
      sessions_per_user: "", "was:sessions_per_user": "2",
      gate_approval: "second", "was:gate_approval": "self",
      allowed_models: "a\nb", "was:allowed_models": "a",
      normal_models: "a", "was:normal_models": "a",
    }));
    expect(answer.saved).toBe(true);
    expect(api.apiChangeSettings).toHaveBeenCalledWith({
      user_cap_usd: 9.18,
      cost_warn_ratio: 0.7,
      sessions_per_user: null,
      gate_approval: "second",
      allowed_models: ["a", "b"],
    });
  });

  it("sends web search and own keys as on or off, and only when changed", async () => {
    await saveOrganisation({}, form({
      web_search: "0", "was:web_search": "1",
      own_keys: "1", "was:own_keys": "1",
    }));
    expect(api.apiChangeSettings).toHaveBeenCalledWith({ web_search: false });
  });

  it("sends how often caps reset and on which day", async () => {
    await saveOrganisation({}, form({
      cap_reset: "weekly", "was:cap_reset": "monthly",
      cap_reset_weekday: "3", "was:cap_reset_weekday": "1",
    }));
    expect(api.apiChangeSettings).toHaveBeenCalledWith({ cap_reset: "weekly", cap_reset_weekday: "3" });
  });

  it("sends nothing when nothing was changed, and no number that is not one", async () => {
    expect((await saveOrganisation({}, form({ gate_approval: "self", "was:gate_approval": "self" }))).saved).toBe(true);
    expect(await saveOrganisation({}, form({ user_cap_usd: "x", "was:user_cap_usd": "" }))).toMatchObject({
      error: "number",
      field: "user_cap_usd",
    });
    expect(api.apiChangeSettings).not.toHaveBeenCalled();
  });

  it("says which bound a refused value went over", async () => {
    api.apiChangeSettings.mockRejectedValue(refusal(422, { error: "above_bound", setting: "user_cap_usd", bound: 10.8 }));
    expect(await saveOrganisation({}, form({ user_cap_usd: "99", "was:user_cap_usd": "10" }))).toMatchObject({
      error: "above_bound",
      field: "user_cap_usd",
      max: 10.8,
    });
  });
});

describe("the admin's actions", () => {
  it("do nothing for a user who is no admin", async () => {
    state.admin = false;
    for (const action of [saveOrganisation, saveProviderKey, inviteUser, changeUser, removeUser]) {
      expect(await action({}, form({ key: "k", email: "a@b.fi", tier: "lite", owner: "o" }))).toMatchObject({ error: "failed" });
    }
    for (const call of Object.values(api)) expect(call).not.toHaveBeenCalled();
  });

  it("an invitation carries the owner id of the address", async () => {
    await inviteUser({}, form({ email: " Liisa@Example.com ", tier: "lite" }));
    expect(api.apiInviteUser).toHaveBeenCalledWith({
      owner_id: expect.stringMatching(/^o_[0-9a-f]{32}$/),
      email: "liisa@example.com",
      tier: "lite",
    });
    expect(await inviteUser({}, form({ email: "liisa", tier: "lite" }))).toMatchObject({ error: "email" });
  });

  it("a cap that was not typed over is not sent", async () => {
    await changeUser({}, form({ owner: "o", tier: "normal", "was:tier": "normal", cap: "9,99", "was:cap": "9,99" }));
    expect(api.apiChangeUser).toHaveBeenLastCalledWith("o", { approver: false });
    await changeUser({}, form({ owner: "o", tier: "lite", "was:tier": "normal", approver: "1", cap: "", "was:cap": "9,99" }));
    expect(api.apiChangeUser).toHaveBeenLastCalledWith("o", { tier: "lite", approver: true, cap_usd: null });
  });
});

describe("savePreferences", () => {
  it("drops the reasoning level with a model that has none", async () => {
    await savePreferences({}, form({ model: "claude-haiku-5-5", effort: "high", own_cap: "5" }));
    expect(api.apiSavePreferences).toHaveBeenCalledWith({ model: "claude-haiku-5-5", effort: null, own_cap_usd: 5.4 });
  });
  it("a cap nobody typed over is not sent, also when it is above a lowered one", async () => {
    await savePreferences({}, form({ model: "", effort: "", own_cap: "8", "was:own_cap": "8" }));
    expect(api.apiSavePreferences).toHaveBeenCalledWith({ model: null, effort: null });
  });
  it("an empty cap is the given one again", async () => {
    await savePreferences({}, form({ model: "", effort: "high", own_cap: "", "was:own_cap": "5" }));
    expect(api.apiSavePreferences).toHaveBeenCalledWith({ model: null, effort: "high", own_cap_usd: null });
  });
});
