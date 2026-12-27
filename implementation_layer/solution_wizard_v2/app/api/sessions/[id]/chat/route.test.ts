import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NextRequest } from "next/server";

// The route's collaborators are mocked so the test exercises only the routing
// logic: mock reply by default, proxy to wizard_api when the agent is enabled,
// and an upstream failure reported as one (never a mock reply in the transcript).
vi.mock("@/lib/session-access", () => ({
  requireOwnedSession: vi.fn(),
}));
vi.mock("@/lib/i18n", () => ({
  getI18n: vi.fn(async () => ({ locale: "fi", t: {} })),
}));
vi.mock("@/lib/sessions", () => ({
  postMessage: vi.fn(async () => undefined),
}));
vi.mock("@/lib/chat-driver", async () => {
  const actual =
    await vi.importActual<typeof import("@/lib/chat-driver")>(
      "@/lib/chat-driver",
    );
  return { ...actual, resolveChatReply: vi.fn(async () => "MOCK") };
});
vi.mock("@/lib/wizard-api-client", () => ({
  wizardAgentChatEnabled: vi.fn(() => false),
  openAgentChatStream: vi.fn(),
  getAgentHarnesses: vi.fn(async () => ["claude-code", "opencode"]),
}));

vi.mock("@/lib/own-key", () => ({ readOwnKey: vi.fn(async () => null) }));
vi.mock("@/lib/profile", () => ({ getProfile: vi.fn(async () => null) }));

import { POST } from "@/app/api/sessions/[id]/chat/route";
import { readOwnKey } from "@/lib/own-key";
import { getProfile } from "@/lib/profile";
import { requireOwnedSession } from "@/lib/session-access";
import { resolveChatReply } from "@/lib/chat-driver";
import { postMessage } from "@/lib/sessions";
import { resetMockSessions, setMockReplyPace, stopMockReply } from "@/lib/mock-sessions";
import {
  getAgentHarnesses,
  openAgentChatStream,
  wizardAgentChatEnabled,
} from "@/lib/wizard-api-client";

function post(message = "hi", extra: Record<string, unknown> = {}) {
  const req = new NextRequest("http://localhost/api/sessions/s1/chat", {
    method: "POST",
    body: JSON.stringify({ message, ...extra }),
  });
  return POST(req, { params: Promise.resolve({ id: "s1" }) });
}

async function readAll(res: Response): Promise<string> {
  const reader = res.body!.getReader();
  const dec = new TextDecoder();
  let out = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    out += dec.decode(value, { stream: true });
  }
  return out;
}

function upstreamSse(...frames: string[]): Response {
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      const enc = new TextEncoder();
      for (const f of frames) c.enqueue(enc.encode(`data: ${f}\n\n`));
      c.close();
    },
  });
  return new Response(body, { status: 200 });
}

beforeEach(() => {
  vi.mocked(requireOwnedSession).mockResolvedValue({
    user: { email: "dev@gaik.local" },
    session: { id: "s1", step: 2 },
  } as never);
  vi.mocked(resolveChatReply).mockResolvedValue("MOCK");
  vi.mocked(wizardAgentChatEnabled).mockReturnValue(false);
});

afterEach(() => vi.clearAllMocks());

describe("POST /sessions/[id]/chat", () => {
  describe("the message that opens the session", () => {
    it("is refused with 409 conversation_begun when the session already has messages, and nothing is sent", async () => {
      vi.mocked(requireOwnedSession).mockResolvedValue({
        user: { email: "dev@gaik.local" },
        session: { id: "s1", step: 1, messages: [{ role: "user", content: "Toisen välilehden viesti." }] },
      } as never);
      vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);

      const res = await post("Luokittele reklamaatiot.", { opening: true });

      expect(res.status).toBe(409);
      expect(await res.json()).toEqual({ error: "conversation_begun" });
      expect(openAgentChatStream).not.toHaveBeenCalled();
      expect(postMessage).not.toHaveBeenCalled();
    });

    it("is refused with 409 conversation_begun while a reply to another tab's message is on its way", async () => {
      vi.mocked(requireOwnedSession).mockResolvedValue({
        user: { email: "dev@gaik.local" },
        session: { id: "s1", step: 1, messages: [], pendingTurn: { userMessage: "Toinen." } },
      } as never);

      const res = await post("Luokittele reklamaatiot.", { opening: true });

      expect(res.status).toBe(409);
      expect(await res.json()).toEqual({ error: "conversation_begun" });
      expect(resolveChatReply).not.toHaveBeenCalled();
    });

    it("goes to the wizard when the conversation is still empty", async () => {
      vi.mocked(requireOwnedSession).mockResolvedValue({
        user: { email: "dev@gaik.local" },
        session: { id: "s1", step: 1, messages: [], pendingTurn: null },
      } as never);
      vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
      vi.mocked(openAgentChatStream).mockResolvedValue(upstreamSse('{"done":true}'));

      const res = await post("Luokittele reklamaatiot.", { opening: true });

      expect(res.status).toBe(200);
      expect(openAgentChatStream).toHaveBeenCalledWith("s1", "Luokittele reklamaatiot.", "fi", [], null, undefined);
    });

    it("does not hold back a later message of a conversation that has begun", async () => {
      vi.mocked(requireOwnedSession).mockResolvedValue({
        user: { email: "dev@gaik.local" },
        session: { id: "s1", step: 1, messages: [{ role: "user", content: "Aiempi." }] },
      } as never);

      const res = await post("Jatketaan.");

      expect(res.status).toBe(200);
      expect(await readAll(res)).toContain('"done":true');
    });
  });

  it("returns 400 on an empty message", async () => {
    const res = await post("   ");
    expect(res.status).toBe(400);
  });

  it("streams the mock reply when the agent is disabled", async () => {
    const res = await post();
    expect(res.headers.get("Content-Type")).toContain("text/event-stream");
    const body = await readAll(res);
    expect(body).toContain('"delta"');
    expect(body).toContain("MOCK");
    expect(body).toContain('"done":true');
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });

  it("stops the scripted reply where it is and stores what was written as stopped", async () => {
    vi.mocked(resolveChatReply).mockResolvedValue("one two three four five six seven eight nine ten");
    setMockReplyPace(40);
    try {
      const res = await post();
      const reader = res.body!.getReader();
      const dec = new TextDecoder();
      // The first word is on its way to the page: the user presses Stop.
      let body = dec.decode((await reader.read()).value, { stream: true });
      expect(stopMockReply("s1")).toBe(true);
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        body += dec.decode(value, { stream: true });
      }

      expect(body).toContain('"stopped":true');
      expect(body).not.toContain('"done":true');
      expect(body).not.toContain("ten");
      const [id, user, stored, note] = vi.mocked(postMessage).mock.calls[0];
      expect([id, user, note]).toEqual(["s1", "hi", "(Pysäytetty)"]);
      expect(stored).toMatch(/^one( two)?( three)?\n\n\(Pysäytetty\)$/);
      // The reply is over: there is nothing left to stop.
      expect(stopMockReply("s1")).toBe(false);
    } finally {
      resetMockSessions();
    }
  });

  it("proxies the upstream agent stream when enabled", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      upstreamSse('{"delta":"AGENT"}', '{"done":true}'),
    );
    const res = await post();
    const body = await readAll(res);
    expect(body).toContain("AGENT");
    // The mock path must not run when the proxy handled the request.
    expect(resolveChatReply).not.toHaveBeenCalled();
  });

  it("answers 502 when the upstream throws, never a mock reply", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockRejectedValue(
      new Error("connect ECONNREFUSED"),
    );
    const res = await post();
    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({ error: "upstream" });
    expect(resolveChatReply).not.toHaveBeenCalled();
  });

  it("answers 502 with the upstream status when the upstream is not ok", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      new Response("nope", { status: 500 }),
    );
    const res = await post();
    expect(res.status).toBe(502);
    expect(await res.json()).toEqual({ error: "upstream", status: 500 });
    expect(resolveChatReply).not.toHaveBeenCalled();
  });

  it.each([
    ["agent_busy", "agent_busy", "30"],
    ["chat_rate_limited", "rate_limited", "12"],
  ])("passes a 429 %s on as %s with its Retry-After", async (upstreamCode, code, retryAfter) => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      new Response(JSON.stringify({ detail: { error: upstreamCode, message: "x" } }), {
        status: 429,
        headers: { "Retry-After": retryAfter },
      }),
    );
    const res = await post();
    expect(res.status).toBe(429);
    expect(res.headers.get("Retry-After")).toBe(retryAfter);
    expect(await res.json()).toEqual({ error: code });
    expect(resolveChatReply).not.toHaveBeenCalled();
  });

  it.each([
    ["session", "session"],
    ["user", "user"],
    ["deployment", "deployment"],
    ["<b>other</b>", "session"],
  ])("passes a 402 usage cap of scope %s on as %s", async (upstreamScope, scope) => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      new Response(
        JSON.stringify({ detail: { error: "usage_cap", message: "x", scope: upstreamScope } }),
        { status: 402 },
      ),
    );
    const res = await post();
    expect(res.status).toBe(402);
    expect(await res.json()).toEqual({ error: "usage_cap", scope });
    expect(resolveChatReply).not.toHaveBeenCalled();
  });

  it("passes a 402 whose body is not JSON on as the session's cap", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(new Response("Payment Required", { status: 402 }));
    const res = await post();
    expect(res.status).toBe(402);
    expect(await res.json()).toEqual({ error: "usage_cap", scope: "session" });
  });

  it("passes a key that needs OpenCode where the api has none on as a 422, not as a full house", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      new Response(JSON.stringify({ detail: { error: "own_key_unavailable", message: "x" } }), { status: 503 }),
    );
    const res = await post();
    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "own_key_unavailable" });
    vi.mocked(openAgentChatStream).mockResolvedValue(new Response("busy", { status: 503 }));
    expect(await (await post()).json()).toEqual({ error: "capacity" });
  });

  it("tells an agent that could not start from a full house", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    for (const [upstream, error] of [
      ["agent_unavailable", "agent_unavailable"],
      ["agent_capacity", "capacity"],
    ]) {
      vi.mocked(openAgentChatStream).mockResolvedValue(
        new Response(JSON.stringify({ detail: { error: upstream, message: "x" } }), { status: 503 }),
      );
      const res = await post();
      expect(res.status).toBe(503);
      expect(await res.json()).toEqual({ error });
    }
  });

  it("answers 409 while the agent is still responding", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      new Response("The wizard is still responding.", { status: 409 }),
    );
    const res = await post();
    expect(res.status).toBe(409);
    expect(await res.json()).toEqual({ error: "busy" });
    expect(resolveChatReply).not.toHaveBeenCalled();
  });
});

describe("POST /sessions/[id]/chat — reply language", () => {
  it("passes the UI locale to the agent", async () => {
    // T5 / 17: the client, wizard_api and the bootstrap prompt all handled the
    // locale; this route was the one place that never sent one, so the agent
    // picked its own language and once answered in Italian.
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      upstreamSse('{"done":true}'),
    );

    await post("hei");

    expect(openAgentChatStream).toHaveBeenCalledWith("s1", "hei", "fi", [], null, undefined);
  });
});

describe("POST /sessions/[id]/chat — the user's own model account", () => {
  const ACCOUNT = {
    provider: "openai" as const,
    key: "sk-proj-own-key-for-the-test-0000000",
    harness: "opencode" as const,
  };

  it("passes on the account this browser keeps for the signed-in user", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(readOwnKey).mockResolvedValueOnce(ACCOUNT);
    vi.mocked(openAgentChatStream).mockResolvedValue(upstreamSse('{"done":true}'));

    await post("hei");

    // Opened for the session's owner, as requireOwnedSession found them.
    expect(readOwnKey).toHaveBeenCalledWith({ email: "dev@gaik.local" });
    expect(openAgentChatStream).toHaveBeenCalledWith(
      "s1",
      "hei",
      "fi",
      [],
      ACCOUNT,
      undefined,
    );
  });

  it("does not send a turn on a key the user's usage tier no longer has", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(readOwnKey).mockResolvedValueOnce(ACCOUNT);
    vi.mocked(getProfile).mockResolvedValueOnce({ own_key: { allowed: false } } as never);

    const res = await post("hei");

    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "own_key_unavailable" });
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });

  it("says so when wizard_api refuses a key the usage tier does not have", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(readOwnKey).mockResolvedValueOnce(ACCOUNT);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      Response.json({ detail: { error: "own_key_not_allowed" } }, { status: 403 }),
    );

    const res = await post("hei");

    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "own_key_unavailable" });
  });

  it("does not send an OpenCode account's turn to an api that does not run OpenCode", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(readOwnKey).mockResolvedValueOnce(ACCOUNT);
    vi.mocked(getAgentHarnesses).mockResolvedValueOnce(["claude-code"]);

    const res = await post("hei");

    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "own_key_unavailable" });
    expect(openAgentChatStream).not.toHaveBeenCalled();
    // Asked afresh: a cached answer could outlive a rollback.
    expect(getAgentHarnesses).toHaveBeenLastCalledWith({ fresh: true });
  });

  it("does not send a Claude Code account's turn to an api that takes no own key", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(readOwnKey).mockResolvedValueOnce({ ...ACCOUNT, harness: "claude-code" });
    vi.mocked(getAgentHarnesses).mockResolvedValueOnce([]);

    const res = await post("hei");

    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "own_key_unavailable" });
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });

  it("does not look for a key when the session is not the caller's", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null as never);

    const res = await post("hei");

    expect(res.status).toBe(404);
    expect(readOwnKey).not.toHaveBeenCalled();
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });

  it("sends nothing on when the session is not the caller's", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(requireOwnedSession).mockResolvedValueOnce(null as never);

    expect((await post("hei")).status).toBe(404);
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });
});

describe("POST /sessions/[id]/chat — a gate another person approved", () => {
  it("passes the gate on, and says when the wizard has been told already", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(Response.json({}, { status: 410 }));
    const send = (body: object) =>
      POST(
        new NextRequest("http://localhost/api/sessions/s1/chat", { method: "POST", body: JSON.stringify(body) }),
        { params: Promise.resolve({ id: "s1" }) },
      );

    expect((await send({ message: "hei", wake: 2 })).status).toBe(410);
    expect(openAgentChatStream).toHaveBeenLastCalledWith("s1", "hei", "fi", [], null, 2);
    await send({ message: "hei", wake: "2; x" });
    expect(openAgentChatStream).toHaveBeenLastCalledWith("s1", "hei", "fi", [], null, undefined);
  });
});

describe("POST /sessions/[id]/chat — attached files", () => {
  it("passes the names of the attached files to the agent", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(upstreamSse('{"done":true}'));

    await post("Katso liitteet.", { attachments: ["raportti.docx", "kuva.png"] });

    expect(openAgentChatStream).toHaveBeenCalledWith("s1", "Katso liitteet.", "fi", ["raportti.docx", "kuva.png"], null, undefined);
  });

  it.each([
    ["not a list", "raportti.docx"],
    ["more than five", ["a", "b", "c", "d", "e", "f"]],
    ["an empty name", [""]],
    ["a name that is not text", [7]],
    ["a name over 255 characters", ["a".repeat(256)]],
  ])("refuses %s with 400 and sends nothing", async (_case, attachments) => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    const res = await post("hei", { attachments });
    expect(res.status).toBe(400);
    expect(openAgentChatStream).not.toHaveBeenCalled();
  });

  it("says a file the session no longer holds is missing", async () => {
    vi.mocked(wizardAgentChatEnabled).mockReturnValue(true);
    vi.mocked(openAgentChatStream).mockResolvedValue(
      Response.json(
        { detail: { error: "attachment_not_found", message: "No such attached file." } },
        { status: 422 },
      ),
    );
    const res = await post("hei", { attachments: ["poistettu.pdf"] });
    expect(res.status).toBe(422);
    expect(await res.json()).toEqual({ error: "attachment_missing" });
  });
});
