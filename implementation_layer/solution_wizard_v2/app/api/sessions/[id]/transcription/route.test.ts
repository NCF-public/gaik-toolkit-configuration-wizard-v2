import { NextRequest } from "next/server";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { GET, PUT } from "@/app/api/sessions/[id]/transcription/route";
import { requireOwnedSession } from "@/lib/session-access";
import { apiChooseTranscription, apiGetTranscription } from "@/lib/wizard-api-client";

vi.mock("@/lib/session-access", () => ({ requireOwnedSession: vi.fn() }));
vi.mock("@/lib/wizard-api-client", () => ({
  apiChooseTranscription: vi.fn(),
  apiGetTranscription: vi.fn(),
}));
vi.mock("@/lib/i18n", () => ({ getI18n: async () => ({ t: {} }), dictionary: () => ({}) }));

const params = { params: Promise.resolve({ id: "s1" }) };
const url = "http://localhost/api/sessions/s1/transcription";
const put = (body: unknown) => PUT(new NextRequest(url, { method: "PUT", body: JSON.stringify(body) }), params);

describe("a session's transcription service", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(requireOwnedSession).mockResolvedValue({ user: { email: "a@example.com" } } as never);
  });

  it("is only for the session's owner", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValue(null as never);
    expect((await GET(new NextRequest(url), params)).status).toBe(404);
    expect((await put({ service: "cloud" })).status).toBe(404);
    expect(apiGetTranscription).not.toHaveBeenCalled();
    expect(apiChooseTranscription).not.toHaveBeenCalled();
  });

  it("passes the choice on, and only something that is a service's id", async () => {
    vi.mocked(apiChooseTranscription).mockResolvedValue(Response.json({ chosen: "cloud" }));
    expect(await (await put({ service: "cloud" })).json()).toEqual({ chosen: "cloud" });
    expect(apiChooseTranscription).toHaveBeenCalledWith("s1", "cloud");
    for (const service of ["../x", "", 1, null]) expect((await put({ service })).status).toBe(400);
    expect(apiChooseTranscription).toHaveBeenCalledTimes(1);
  });

  it("does not take a refusal for a choice", async () => {
    vi.mocked(apiChooseTranscription).mockResolvedValue(
      Response.json({ detail: { error: "transcription_not_allowed", message: "no" } }, { status: 409 }),
    );
    expect((await put({ service: "cloud" })).status).toBe(409);
  });
});
