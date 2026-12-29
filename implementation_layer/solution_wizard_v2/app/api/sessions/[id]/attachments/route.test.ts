import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

vi.mock("@/lib/session-access", () => ({
  requireOwnedSession: vi.fn(async () => ({ user: { email: "dev@gaik.local" } })),
}));
// Who is asking, for an address on the maintenance list (lib/maintenance-route).
vi.mock("@/lib/current-user", () => ({
  getCurrentUser: vi.fn(async () => ({ email: "dev@gaik.local" })),
}));
vi.mock("@/lib/wizard-api-client", () => ({
  wizardAgentChatEnabled: vi.fn(() => true),
  apiUploadAttachment: vi.fn(),
  apiListAttachments: vi.fn(),
  apiDeleteAttachment: vi.fn(),
}));
vi.mock("@/lib/audit", () => ({ audit: vi.fn() }));
vi.mock("@/lib/i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/i18n")>();
  return { ...actual, getI18n: async () => ({ locale: "en", t: actual.dictionary("en") }) };
});

import { DELETE, GET, POST } from "@/app/api/sessions/[id]/attachments/route";
import { requireOwnedSession } from "@/lib/session-access";
import {
  apiDeleteAttachment,
  apiListAttachments,
  apiUploadAttachment,
  wizardAgentChatEnabled,
} from "@/lib/wizard-api-client";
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

const params = { params: Promise.resolve({ id: "s1" }) };

function remove(body: unknown, headers: Record<string, string> = {}) {
  const req = new NextRequest("http://localhost/api/sessions/s1/attachments", {
    method: "DELETE",
    headers: { "content-type": "application/json", ...headers },
    body: JSON.stringify(body),
  });
  return DELETE(req, params);
}

describe("the files no message took yet", () => {
  it("lists them for the field, in the api's order", async () => {
    vi.mocked(apiListAttachments).mockResolvedValue(
      Response.json({ files: [{ name: "spec.docx", kind: "docx", bytes: 9 }, { name: "kuva.png", bytes: 3 }] }),
    );
    const res = await GET(new NextRequest("http://localhost/api/sessions/s1/attachments"), params);
    expect(res.status).toBe(200);
    expect(await res.json()).toEqual({
      files: [
        { name: "spec.docx", bytes: 9 },
        { name: "kuva.png", bytes: 3 },
      ],
    });
  });

  it("lists none for a session that is not the user's, or without wizard_api", async () => {
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null);
    expect((await GET(new NextRequest("http://localhost/api/sessions/s1/attachments"), params)).status).toBe(404);
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(false);
    const res = await GET(new NextRequest("http://localhost/api/sessions/s1/attachments"), params);
    expect(await res.json()).toEqual({ files: [] });
    expect(apiListAttachments).not.toHaveBeenCalled();
  });
});

describe("taking a file off the message", () => {
  it("names the file in the body, and the audit line does not name it", async () => {
    vi.mocked(apiDeleteAttachment).mockResolvedValue(new Response(null, { status: 204 }));
    const res = await remove({ name: "Potilas Virtanen.pdf" });
    expect(res.status).toBe(204);
    expect(apiDeleteAttachment).toHaveBeenCalledWith("s1", "Potilas Virtanen.pdf");
    expect(audit).toHaveBeenCalledWith("chat.attachment.delete", expect.anything());
    expect(JSON.stringify(vi.mocked(audit).mock.calls)).not.toContain("Virtanen");
  });

  it("passes on the refusal of a file a message took, and audits nothing", async () => {
    vi.mocked(apiDeleteAttachment).mockResolvedValue(
      Response.json({ detail: { error: "attachment_sent" } }, { status: 409 }),
    );
    expect((await remove({ name: "spec.docx" })).status).toBe(409);
    expect(audit).not.toHaveBeenCalled();
  });

  it("refuses a write from another site, another's session and a body without a name", async () => {
    expect((await remove({ name: "a.txt" }, { origin: "https://elsewhere.example" })).status).toBe(403);
    expect(requireOwnedSession).not.toHaveBeenCalled();
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null);
    expect((await remove({ name: "a.txt" })).status).toBe(404);
    expect((await remove({})).status).toBe(400);
    expect((await remove({ name: "x".repeat(256) })).status).toBe(400);
    expect(apiDeleteAttachment).not.toHaveBeenCalled();
  });
});

describe("attachments during a maintenance break", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("refuses the upload, the listing and the removal before the session lookup, which the proxy cannot do here", async () => {
    vi.stubEnv("WIZARD_MAINTENANCE", "on");
    for (const res of [
      await upload(),
      await GET(new NextRequest("http://localhost/api/sessions/s1/attachments"), params),
      await remove({ name: "minutes.docx" }),
    ]) {
      expect(res.status).toBe(503);
      expect(res.headers.get("x-wizard-maintenance")).toBe("on");
      expect(res.headers.get("retry-after")).toBeTruthy();
    }
    expect(requireOwnedSession).not.toHaveBeenCalled();
    expect(apiUploadAttachment).not.toHaveBeenCalled();
    expect(apiListAttachments).not.toHaveBeenCalled();
    expect(apiDeleteAttachment).not.toHaveBeenCalled();
  });

  it("lets an address on the maintenance list through, to its own session only", async () => {
    vi.stubEnv("WIZARD_MAINTENANCE", "on");
    vi.stubEnv("WIZARD_MAINTENANCE_ALLOW", "dev@gaik.local");
    vi.mocked(apiListAttachments).mockResolvedValue(Response.json({ files: [] }));
    const listed = await GET(new NextRequest("http://localhost/api/sessions/s1/attachments"), params);
    expect(listed.status).toBe(200);
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null);
    expect((await upload()).status).toBe(404);
  });
});
