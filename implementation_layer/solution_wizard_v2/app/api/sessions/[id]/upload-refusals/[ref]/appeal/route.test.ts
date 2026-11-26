import { beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/lib/session-access", () => ({
  requireOwnedSession: vi.fn(async () => ({ user: { email: "dev@gaik.local" } })),
}));
vi.mock("@/lib/wizard-api-client", () => ({
  wizardApiEnabled: vi.fn(() => true),
  apiAppealUploadRefusal: vi.fn(),
}));
vi.mock("@/lib/audit", () => ({ audit: vi.fn() }));
vi.mock("@/lib/i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/i18n")>();
  return { ...actual, getI18n: async () => ({ locale: "en", t: actual.dictionary("en") }) };
});

import { POST } from "@/app/api/sessions/[id]/upload-refusals/[ref]/appeal/route";
import { requireOwnedSession } from "@/lib/session-access";
import { apiAppealUploadRefusal } from "@/lib/wizard-api-client";

const REF = "3f1c2a4e-5b6d-4e7f-8a9b-0c1d2e3f4a5b";
const TRACE = "trace-appeal-001";

async function appeal(ref = REF, note = "an incident report") {
  const form = new FormData();
  form.append("note", note);
  form.append("file", new File(["hello"], "report.txt"), "report.txt");
  const encoded = new Response(form);
  const body = await encoded.arrayBuffer();
  const req = new NextRequest(`http://localhost/api/sessions/s1/upload-refusals/${ref}/appeal`, {
    method: "POST",
    headers: {
      "x-trace-id": TRACE,
      "content-type": encoded.headers.get("content-type") ?? "",
      "content-length": String(body.byteLength),
    },
    body,
  });
  return POST(req, { params: Promise.resolve({ id: "s1", ref }) });
}

describe("asking for a review of a refused upload", () => {
  beforeEach(() => {
    vi.mocked(apiAppealUploadRefusal).mockReset();
    vi.mocked(requireOwnedSession).mockResolvedValue({ user: { email: "dev@gaik.local" } } as never);
  });

  it("relays the note and the file to the api under the reference", async () => {
    vi.mocked(apiAppealUploadRefusal).mockResolvedValue(
      Response.json({ reference: REF, appealed: true, kept_days: 14 }, { status: 201 }),
    );
    const res = await appeal();
    expect(res.status).toBe(201);
    const [id, ref, form] = vi.mocked(apiAppealUploadRefusal).mock.calls[0];
    expect([id, ref]).toEqual(["s1", REF]);
    expect(form.get("note")).toBe("an incident report");
    expect((form.get("file") as File).name).toBe("report.txt");
  });

  it("keeps the api's reason when the request is not taken", async () => {
    const detail = { error: "appeal_rate_limited", message: "at most 5 a day", trace_id: TRACE };
    vi.mocked(apiAppealUploadRefusal).mockResolvedValue(Response.json({ detail }, { status: 429 }));
    const res = await appeal();
    expect(res.status).toBe(429);
    expect((await res.json()).detail.error).toBe("appeal_rate_limited");
  });

  it("answers 404 for another user's session and for a reference that is not one", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null as never);
    expect((await appeal()).status).toBe(404);
    expect((await appeal("not-a-reference")).status).toBe(404);
    expect(apiAppealUploadRefusal).not.toHaveBeenCalled();
  });

  it("refuses a note longer than the api takes", async () => {
    expect((await appeal(REF, "x".repeat(1001))).status).toBe(400);
    expect(apiAppealUploadRefusal).not.toHaveBeenCalled();
  });

  it("measures the note with its line breaks as the api stores them", async () => {
    vi.mocked(apiAppealUploadRefusal).mockResolvedValue(
      Response.json({ reference: REF, appealed: true, kept_days: 14 }, { status: 201 }),
    );
    // 1,000 characters once each CRLF is one line break.
    const note = "ab\r\n".repeat(333) + "x";
    expect(note.length).toBeGreaterThan(1000);
    expect((await appeal(REF, note)).status).toBe(201);
    const [, , form] = vi.mocked(apiAppealUploadRefusal).mock.calls[0];
    expect(form.get("note")).toBe("ab\n".repeat(333) + "x");
  });
});
