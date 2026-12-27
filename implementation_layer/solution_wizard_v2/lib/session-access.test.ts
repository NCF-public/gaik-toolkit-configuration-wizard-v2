import { beforeEach, describe, expect, it, vi } from "vitest";
import type { WizardSession } from "@/lib/mock-sessions";

const currentUserMock = vi.hoisted(() => ({ getCurrentUser: vi.fn() }));
vi.mock("@/lib/current-user", () => currentUserMock);

// The mock store's rule: a session is owned by the address (`sessionOwnerFor`);
// against wizard_api it is the owner id, covered in sessions.test.ts.
const sessionsMock = vi.hoisted(() => ({
  getSession: vi.fn(),
  lookUpSession: vi.fn(),
  claimLegacySessions: vi.fn(),
  sessionOwnerFor: (user: { email: string }) => `owner:${user.email}`,
}));
vi.mock("@/lib/sessions", () => sessionsMock);

const api = vi.hoisted(() => ({ wizardApiEnabled: vi.fn(() => true) }));
vi.mock("@/lib/wizard-api-client", () => api);

import { getSessionForUser, openSessionForUser, requireOwnedSession, requireReadableSession } from "@/lib/session-access";

const session = { id: "s1", userId: "owner:owner@gaik.local" } as unknown as WizardSession;

beforeEach(() => {
  vi.clearAllMocks();
});

describe("getSessionForUser", () => {
  it("returns undefined when the session does not exist", async () => {
    sessionsMock.lookUpSession.mockResolvedValue(undefined);
    expect(await getSessionForUser("s1", { email: "owner@gaik.local" })).toBeUndefined();
  });

  it("returns undefined when the session belongs to someone else", async () => {
    sessionsMock.lookUpSession.mockResolvedValue(session);
    expect(await getSessionForUser("s1", { email: "someone-else@gaik.local" })).toBeUndefined();
  });

  it("returns the session when the caller owns it, after moving their old sessions", async () => {
    sessionsMock.lookUpSession.mockResolvedValue(session);
    expect(await getSessionForUser("s1", { email: "owner@gaik.local" })).toBe(session);
    expect(sessionsMock.claimLegacySessions).toHaveBeenCalledWith({ email: "owner@gaik.local" });
  });
});

describe("openSessionForUser", () => {
  it("tells a session that could not be read apart from one that is not there", async () => {
    sessionsMock.lookUpSession.mockResolvedValue("unavailable");
    expect(await openSessionForUser("s1", { email: "owner@gaik.local" })).toBe("unavailable");
    expect(await getSessionForUser("s1", { email: "owner@gaik.local" })).toBeUndefined();
    sessionsMock.lookUpSession.mockResolvedValue(undefined);
    expect(await openSessionForUser("s1", { email: "owner@gaik.local" })).toBeUndefined();
  });

  it("does not open another user's session", async () => {
    sessionsMock.lookUpSession.mockResolvedValue(session);
    expect(await openSessionForUser("s1", { email: "someone-else@gaik.local" })).toBeUndefined();
  });
});

describe("requireOwnedSession", () => {
  it("returns null when there is no signed-in user", async () => {
    currentUserMock.getCurrentUser.mockResolvedValue(null);
    expect(await requireOwnedSession("s1")).toBeNull();
    expect(sessionsMock.lookUpSession).not.toHaveBeenCalled();
  });

  it("returns null when the signed-in user does not own the session", async () => {
    currentUserMock.getCurrentUser.mockResolvedValue({ email: "someone-else@gaik.local" });
    sessionsMock.lookUpSession.mockResolvedValue(session);
    expect(await requireOwnedSession("s1")).toBeNull();
  });

  it("returns the user + session when ownership checks out", async () => {
    currentUserMock.getCurrentUser.mockResolvedValue({ email: "owner@gaik.local" });
    sessionsMock.lookUpSession.mockResolvedValue(session);
    const result = await requireOwnedSession("s1");
    expect(result).toEqual({ user: { email: "owner@gaik.local" }, session });
  });
});

describe("requireReadableSession", () => {
  const approver = { email: "approver@gaik.local" };
  const waiting = { ...session, approval: { request: { gate: "gate_1", at: "", fingerprint: "f" } } };

  it("is the owner's, and an approver's while a gate awaits them", async () => {
    currentUserMock.getCurrentUser.mockResolvedValue({ email: "owner@gaik.local" });
    sessionsMock.getSession.mockResolvedValue(session);
    expect((await requireReadableSession("s1"))?.session).toBe(session);

    currentUserMock.getCurrentUser.mockResolvedValue(approver);
    expect(await requireReadableSession("s1")).toBeNull();
    sessionsMock.getSession.mockResolvedValue(waiting);
    expect((await requireReadableSession("s1"))?.session).toBe(waiting);
  });

  it("is the owner's alone in the mock store, and nobody's without a sign-in", async () => {
    api.wizardApiEnabled.mockReturnValueOnce(false);
    currentUserMock.getCurrentUser.mockResolvedValue(approver);
    sessionsMock.getSession.mockResolvedValue(waiting);
    expect(await requireReadableSession("s1")).toBeNull();

    currentUserMock.getCurrentUser.mockResolvedValue(null);
    expect(await requireReadableSession("s1")).toBeNull();
  });
});
