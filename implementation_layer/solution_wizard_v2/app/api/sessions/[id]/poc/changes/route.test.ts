import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/lib/session-access", () => ({ requireReadableSession: vi.fn() }));
vi.mock("@/lib/wizard-api-client", () => ({ wizardApiEnabled: vi.fn(() => true), apiGetPocChanges: vi.fn() }));

import { GET } from "./route";
import { requireReadableSession } from "@/lib/session-access";
import { apiGetPocChanges } from "@/lib/wizard-api-client";

const get = () =>
  GET(new NextRequest("http://localhost/api/sessions/s1/poc/changes"), { params: Promise.resolve({ id: "s1" }) });

describe("package changes relay", () => {
  beforeEach(() => {
    vi.mocked(apiGetPocChanges).mockReset();
    vi.mocked(requireReadableSession).mockResolvedValue({ user: { email: "dev@gaik.local" }, session: {} } as never);
  });

  it("passes the api's answer on, uncached", async () => {
    const answer = { compared: true, version: "v2", files: [] };
    vi.mocked(apiGetPocChanges).mockResolvedValue(Response.json(answer));
    const res = await get();
    expect(await res.json()).toEqual(answer);
    expect(res.headers.get("cache-control")).toBe("no-store");
  });

  it("asks nothing of the api for a session the user may not read", async () => {
    vi.mocked(requireReadableSession).mockResolvedValue(null);
    expect((await get()).status).toBe(404);
    expect(apiGetPocChanges).not.toHaveBeenCalled();
  });

  it("is an error when the api cannot be reached", async () => {
    vi.mocked(apiGetPocChanges).mockRejectedValue(new Error("down"));
    expect((await get()).ok).toBe(false);
  });
});
