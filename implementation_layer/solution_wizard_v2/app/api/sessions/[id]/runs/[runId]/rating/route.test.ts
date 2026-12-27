import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// The owner check, the api and the logger are mocked: the test exercises the
// body check, what the api's answers become, and that the comment is not logged.
vi.mock("@/lib/session-access", () => ({ requireOwnedSession: vi.fn() }));
vi.mock("@/lib/wizard-api-client", () => ({
  apiRateRun: vi.fn(),
  apiRemoveRating: vi.fn(),
  wizardApiEnabled: vi.fn(() => true),
}));
vi.mock("@/lib/logger", () => {
  const log = { info: vi.fn(), warn: vi.fn(), error: vi.fn() };
  return { logger: { ...log, child: vi.fn(() => log) } };
});

import { DELETE, POST } from "@/app/api/sessions/[id]/runs/[runId]/rating/route";
import { requireOwnedSession } from "@/lib/session-access";
import { apiRateRun, apiRemoveRating, wizardApiEnabled } from "@/lib/wizard-api-client";
import { logger } from "@/lib/logger";

const COMMENT = "Soita 040 123 4567 tai maija@example.com";
const KEPT = {
  run_id: "run-1",
  rating: "down",
  comment: "Soita [poistettu] tai [poistettu]",
  blueprint_version: 4,
  rated_at: "2026-12-17T10:00:00Z",
};

function post(body: unknown, runId = "run-1") {
  const req = new NextRequest(`http://localhost/api/sessions/s1/runs/${runId}/rating`, {
    method: "POST",
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
  return POST(req, { params: Promise.resolve({ id: "s1", runId }) });
}

const owned = (recording: string | undefined) =>
  vi.mocked(requireOwnedSession).mockResolvedValue({
    user: { email: "dev@gaik.local" },
    session: { id: "s1", recording, activeVersion: 4 },
  } as never);

/** Every argument the logger was given, as one text. */
const logged = () =>
  JSON.stringify([
    ...vi.mocked(logger.info).mock.calls,
    ...vi.mocked(logger.warn).mock.calls,
    ...vi.mocked(logger.error).mock.calls,
  ]);

beforeEach(() => {
  owned("stored");
  vi.mocked(wizardApiEnabled).mockReturnValue(true);
  vi.mocked(apiRateRun).mockResolvedValue(Response.json(KEPT, { status: 201 }));
});

afterEach(() => vi.clearAllMocks());

describe("POST /sessions/[id]/runs/[runId]/rating", () => {
  it("answers 404 for a session that is not the signed-in user's, and sends nothing", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValue(null);

    const res = await post({ rating: "up" });

    expect(res.status).toBe(404);
    expect(apiRateRun).not.toHaveBeenCalled();
  });

  it("sends the thumb and the trimmed comment on, and answers with what the api kept", async () => {
    const res = await post({ rating: "down", comment: `  ${COMMENT} ` });

    expect(apiRateRun).toHaveBeenCalledWith("s1", "run-1", { rating: "down", comment: COMMENT });
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual(KEPT);
  });

  it("sends a thumb alone with no comment", async () => {
    await post({ rating: "up" });

    expect(apiRateRun).toHaveBeenCalledWith("s1", "run-1", { rating: "up", comment: null });
  });

  it.each([
    ["an unknown thumb", { rating: "meh" }],
    ["a comment over 1000 characters", { rating: "up", comment: "a".repeat(1001) }],
    ["a comment that is not text", { rating: "up", comment: { text: "x" } }],
    ["a body that is not JSON", "not json"],
  ])("refuses %s with 422 before it reaches the api", async (_name, body) => {
    const res = await post(body);

    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "invalid_rating" });
    expect(apiRateRun).not.toHaveBeenCalled();
  });

  it.each([
    [409, { detail: { error: "rating_not_asked" } }, 409, "rating_not_asked"],
    [404, { detail: { error: "run_not_found", message: "no run /var/x" } }, 404, "run_not_found"],
    [422, { detail: [{ msg: "too long" }] }, 422, "invalid_rating"],
    [429, { detail: { error: "rate_limited" } }, 429, "rate_limited"],
    [500, { detail: "Traceback ... /srv/app.py" }, 502, "upstream"],
  ])("passes the api's %i on as %i with a fixed code and none of its text", async (status, body, shown, code) => {
    vi.mocked(apiRateRun).mockResolvedValue(Response.json(body, { status }));

    const res = await post({ rating: "up" });

    expect(res.status).toBe(shown);
    expect(await res.json()).toEqual({ error: code });
  });

  it("passes the api's Retry-After on with a 429", async () => {
    vi.mocked(apiRateRun).mockResolvedValue(
      Response.json({}, { status: 429, headers: { "Retry-After": "30" } }),
    );

    const res = await post({ rating: "up" });

    expect(res.headers.get("Retry-After")).toBe("30");
  });

  it("answers 502 when the api cannot be reached or answers with something else than a rating", async () => {
    vi.mocked(apiRateRun).mockRejectedValueOnce(new TypeError(`fetch failed: ${COMMENT}`));
    expect((await post({ rating: "up" })).status).toBe(502);

    vi.mocked(apiRateRun).mockResolvedValueOnce(Response.json({ ok: true }, { status: 201 }));
    expect((await post({ rating: "up" })).status).toBe(502);
  });

  it("never logs the comment, whatever the outcome", async () => {
    await post({ rating: "down", comment: COMMENT });
    vi.mocked(apiRateRun).mockResolvedValueOnce(Response.json({ detail: COMMENT }, { status: 500 }));
    await post({ rating: "down", comment: COMMENT });
    vi.mocked(apiRateRun).mockRejectedValueOnce(new Error(COMMENT));
    await post({ rating: "down", comment: COMMENT });

    expect(vi.mocked(logger.error)).toHaveBeenCalled();
    expect(logged()).not.toContain("040 123 4567");
    expect(logged()).not.toContain("maija@example.com");
  });

  describe("in mock mode", () => {
    beforeEach(() => vi.mocked(wizardApiEnabled).mockReturnValue(false));

    it("answers as the api would in a stored session, and keeps nothing", async () => {
      const res = await post({ rating: "up", comment: "Hyvä" });

      expect(res.status).toBe(201);
      expect(await res.json()).toMatchObject({ run_id: "run-1", rating: "up", comment: "Hyvä", blueprint_version: 4 });
      expect(apiRateRun).not.toHaveBeenCalled();
    });

    it.each(["not_stored", "not_asked", undefined])("refuses with rating_not_asked where the answer is %s", async (recording) => {
      owned(recording);

      const res = await post({ rating: "up" });

      expect(res.status).toBe(409);
      expect(await res.json()).toEqual({ error: "rating_not_asked" });
    });
  });
});

function remove(runId = "run-1") {
  const req = new NextRequest(`http://localhost/api/sessions/s1/runs/${runId}/rating`, { method: "DELETE" });
  return DELETE(req, { params: Promise.resolve({ id: "s1", runId }) });
}

describe("DELETE /sessions/[id]/runs/[runId]/rating", () => {
  // In braces: a mock returned from beforeEach would be called as its cleanup.
  beforeEach(() => {
    vi.mocked(apiRemoveRating).mockResolvedValue(new Response(null, { status: 204 }));
  });

  it("answers 404 for a session that is not the signed-in user's, and sends nothing", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValue(null as never);

    const res = await remove();

    expect(res.status).toBe(404);
    expect(apiRemoveRating).not.toHaveBeenCalled();
  });

  it("takes the rating back through the api and answers 204", async () => {
    const res = await remove();

    expect(res.status).toBe(204);
    expect(apiRemoveRating).toHaveBeenCalledWith("s1", "run-1");
  });

  it.each([
    [409, { error: "rating_not_asked" }],
    [404, { error: "run_not_found" }],
    [500, { error: "upstream" }],
  ])("turns the api's %s into its own answer, without the api's text", async (status, body) => {
    vi.mocked(apiRemoveRating).mockResolvedValue(Response.json({ detail: "secret upstream text" }, { status }));

    const res = await remove();

    expect(await res.json()).toEqual(body);
    expect(logged()).not.toContain("secret upstream text");
  });

  it("passes the api's Retry-After on with a 429", async () => {
    vi.mocked(apiRemoveRating).mockResolvedValue(
      Response.json({}, { status: 429, headers: { "Retry-After": "12" } }),
    );

    const res = await remove();

    expect(res.status).toBe(429);
    expect(res.headers.get("Retry-After")).toBe("12");
  });

  it("answers 502 when the api cannot be reached", async () => {
    vi.mocked(apiRemoveRating).mockRejectedValueOnce(new TypeError("fetch failed"));

    expect((await remove()).status).toBe(502);
  });

  describe("in mock mode", () => {
    beforeEach(() => vi.mocked(wizardApiEnabled).mockReturnValue(false));

    it("answers 204 in a stored session and sends nothing", async () => {
      expect((await remove()).status).toBe(204);
      expect(apiRemoveRating).not.toHaveBeenCalled();
    });

    it("refuses with rating_not_asked where storing was not allowed", async () => {
      owned("not_stored");

      const res = await remove();

      expect(res.status).toBe(409);
      expect(await res.json()).toEqual({ error: "rating_not_asked" });
    });
  });
});
