import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/lib/session-access", () => ({ requireOwnedSession: vi.fn() }));
vi.mock("@/lib/wizard-api-client", () => ({
  apiListRatings: vi.fn(),
  wizardApiEnabled: vi.fn(() => true),
}));

import { GET } from "@/app/api/sessions/[id]/ratings/route";
import { requireOwnedSession } from "@/lib/session-access";
import { apiListRatings, wizardApiEnabled } from "@/lib/wizard-api-client";

const RATING = {
  run_id: "run-1",
  rating: "up",
  comment: "Hyvä",
  blueprint_version: 2,
  rated_at: "2026-12-17T10:00:00Z",
};

function get() {
  const req = new NextRequest("http://localhost/api/sessions/s1/ratings");
  return GET(req, { params: Promise.resolve({ id: "s1" }) });
}

beforeEach(() => {
  vi.mocked(requireOwnedSession).mockResolvedValue({
    user: { email: "dev@gaik.local" },
    session: { id: "s1", recording: "stored" },
  } as never);
  vi.mocked(wizardApiEnabled).mockReturnValue(true);
  vi.mocked(apiListRatings).mockResolvedValue(Response.json([RATING]));
});

afterEach(() => vi.clearAllMocks());

describe("GET /sessions/[id]/ratings", () => {
  it("answers 404 for a session that is not the signed-in user's, and asks the api nothing", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValue(null);

    const res = await get();

    expect(res.status).toBe(404);
    expect(apiListRatings).not.toHaveBeenCalled();
  });

  it("passes the ratings on in the api's shape, uncached", async () => {
    const res = await get();

    expect(res.status).toBe(200);
    expect(res.headers.get("Cache-Control")).toBe("no-store");
    expect(await res.json()).toEqual([RATING]);
    expect(apiListRatings).toHaveBeenCalledWith("s1");
  });

  it("passes nothing on beyond the rating's own fields, and skips what is not a rating", async () => {
    vi.mocked(apiListRatings).mockResolvedValue(
      Response.json([{ ...RATING, owner_id: "u-123", raw_comment: "secret" }, { run_id: "x" }]),
    );

    expect(await (await get()).json()).toEqual([RATING]);
  });

  it.each([
    [404, 404],
    [500, 502],
  ])("answers the api's %i as %i", async (status, shown) => {
    vi.mocked(apiListRatings).mockResolvedValue(Response.json({ detail: "boom" }, { status }));

    expect((await get()).status).toBe(shown);
  });

  it("answers 502 when the api cannot be reached", async () => {
    vi.mocked(apiListRatings).mockRejectedValue(new TypeError("fetch failed"));

    expect((await get()).status).toBe(502);
  });

  it("lists none in mock mode, which keeps none", async () => {
    vi.mocked(wizardApiEnabled).mockReturnValue(false);

    expect(await (await get()).json()).toEqual([]);
    expect(apiListRatings).not.toHaveBeenCalled();
  });
});
