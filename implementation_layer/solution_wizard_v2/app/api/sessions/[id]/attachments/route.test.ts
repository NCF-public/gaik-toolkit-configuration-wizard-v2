import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/lib/session-access", () => ({
  requireOwnedSession: vi.fn(async () => ({ user: { email: "dev@gaik.local" } })),
}));
vi.mock("@/lib/wizard-api-client", () => ({
  wizardAgentChatEnabled: vi.fn(() => true),
  apiUploadAttachment: vi.fn(),
}));
vi.mock("@/lib/audit", () => ({ audit: vi.fn() }));
vi.mock("@/lib/i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/i18n")>();
  return { ...actual, getI18n: async () => ({ locale: "en", t: actual.dictionary("en") }) };
});

import { POST } from "@/app/api/sessions/[id]/attachments/route";
import { requireOwnedSession } from "@/lib/session-access";
import { apiUploadAttachment, wizardAgentChatEnabled } from "@/lib/wizard-api-client";
import { audit } from "@/lib/audit";
import { dictionary } from "@/lib/i18n";

const en = dictionary("en").chatAttach;

async function upload(name = "minutes.docx", headers: Record<string, string> = {}) {
  const form = new FormData();
  form.append("file", new File(["hello"], name), name);
  // Encoded up front: the route refuses a body that does not say its length.
  const encoded = new Response(form);
  const body = await encoded.arrayBuffer();
  const req = new NextRequest("http://localhost/api/sessions/s1/attachments", {
    method: "POST",
    headers: {
      "content-type": encoded.headers.get("content-type") ?? "",
      "content-length": String(body.byteLength),
      ...headers,
    },
    body,
  });
  return POST(req, { params: Promise.resolve({ id: "s1" }) });
}

beforeEach(() => {
  vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
});
afterEach(() => vi.clearAllMocks());

describe("chat attachment upload", () => {
  it("refuses a write from another site before it reads the session", async () => {
    const res = await upload("minutes.docx", { origin: "https://elsewhere.example" });
    expect(res.status).toBe(403);
    expect(requireOwnedSession).not.toHaveBeenCalled();
    expect(apiUploadAttachment).not.toHaveBeenCalled();
  });

  it("answers 404 for a session that is not the user's", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null);
    const res = await upload();
    expect(res.status).toBe(404);
    expect(apiUploadAttachment).not.toHaveBeenCalled();
  });

  it("refuses a body that says it is over the limit without sending it on", async () => {
    const req = new NextRequest("http://localhost/api/sessions/s1/attachments", {
      method: "POST",
      headers: { "content-type": "multipart/form-data; boundary=x", "content-length": String(30 * 1024 * 1024) },
      body: "x",
    });
    const res = await POST(req, { params: Promise.resolve({ id: "s1" }) });
    expect(res.status).toBe(413);
    expect((await res.json()).message).toContain("20 MB");
    expect(apiUploadAttachment).not.toHaveBeenCalled();
  });

  it("passes the kept name on, and the audit line has the size but not the name", async () => {
    vi.mocked(apiUploadAttachment).mockResolvedValue(
      Response.json({ name: "minutes-2.docx", bytes: 5, kind: "docx", metadata_removed: false }, { status: 201 }),
    );
    const res = await upload();
    expect(res.status).toBe(201);
    expect(await res.json()).toEqual({ name: "minutes-2.docx", bytes: 5 });
    expect(audit).toHaveBeenCalledWith("chat.attachment.upload", expect.objectContaining({ action: "5 B" }));
    expect(JSON.stringify(vi.mocked(audit).mock.calls)).not.toContain("minutes");
  });

  it("words a refused type in the page's language, with the types it takes", async () => {
    vi.mocked(apiUploadAttachment).mockResolvedValue(
      Response.json({ detail: { error: "input_type_not_accepted", message: "'.exe' is not accepted" } }, { status: 415 }),
    );
    const res = await upload("tool.exe");
    expect(res.status).toBe(415);
    const body = await res.json();
    expect(body.error).toBe("attachment_refused");
    expect(body.message).toContain("Word (DOCX)");
  });

  it("says the session is full when it holds the most files it may", async () => {
    vi.mocked(apiUploadAttachment).mockResolvedValue(
      Response.json({ detail: { error: "input_rejected", reason: "attachment_limit", message: "x" } }, { status: 422 }),
    );
    const res = await upload();
    expect(res.status).toBe(422);
    expect((await res.json()).message).toBe(en.sessionFull.replace("{n}", "30"));
  });

  it("never passes on an api error's own words, which can name server paths", async () => {
    vi.mocked(apiUploadAttachment).mockResolvedValue(
      Response.json({ detail: "OSError: No space left on device: '/srv/wizard/out/abc/attachments'" }, { status: 500 }),
    );
    const res = await upload();
    expect(res.status).toBe(502);
    const text = await res.text();
    expect(text).not.toContain("/srv/wizard");
    expect(JSON.parse(text).message).toBe(en.failed);
  });

  it("without wizard_api takes a readable type and refuses another, keeping nothing", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(false);
    expect((await upload("minutes.docx")).status).toBe(201);
    expect((await upload("tool.exe")).status).toBe(415);
    expect(apiUploadAttachment).not.toHaveBeenCalled();
  });
});
