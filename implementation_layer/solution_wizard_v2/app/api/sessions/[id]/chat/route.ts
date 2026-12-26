// SSE streaming endpoint for the mock chat reply.
// Streams the reply as text/event-stream, token by token. Mock: the reply is
// phase-aware and in the user's language (i18n cookie).

import { NextRequest } from "next/server";
import { getI18n } from "@/lib/i18n";
import { requireOwnedSession } from "@/lib/session-access";
import { readOwnKey } from "@/lib/own-key";
import { getProfile } from "@/lib/profile";
import { postMessage } from "@/lib/sessions";
import { resolveChatReply, toStreamTokens } from "@/lib/chat-driver";
import {
  getAgentHarnesses,
  openAgentChatStream,
  wizardAgentChatEnabled,
} from "@/lib/wizard-api-client";
import { withLogging } from "@/lib/with-logging";
import { chatMessageTooLong } from "@/lib/chat-limits";
import { MAX_ATTACHMENTS_PER_MESSAGE } from "@/lib/chat-attachments";
import { STOPPED_NOTE, withStoppedNote } from "@/lib/chat-stopped";
import { beginMockReply, endMockReply, mockReplyPace } from "@/lib/mock-sessions";
import { setContextUserId, getTraceId } from "@/lib/request-context";
import { logger } from "@/lib/logger";

export const dynamic = "force-dynamic";

const SSE_HEADERS = {
  "Content-Type": "text/event-stream; charset=utf-8",
  "Cache-Control": "no-cache, no-transform",
  Connection: "keep-alive",
} as const;

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

function sse(data: unknown): Uint8Array {
  return new TextEncoder().encode(`data: ${JSON.stringify(data)}\n\n`);
}

export const POST = withLogging("chat.post", async (
  req: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) => {
  const { id } = await params;
  const body = await req.json().catch(() => ({}));
  const userMessage = ((body?.message as string) ?? "").trim();

  const wake = [1, 2, 3, 4].includes(body?.wake) ? (body.wake as number) : undefined;

  if (!userMessage) {
    return new Response("Empty message", { status: 400 });
  }
  if (chatMessageTooLong(userMessage)) {
    return new Response("Message too long", { status: 413 });
  }
  // Files attached to the message, by the names their upload gave them;
  // wizard_api checks that the session holds each one.
  const attachments: unknown = body?.attachments ?? [];
  if (
    !Array.isArray(attachments) ||
    attachments.length > MAX_ATTACHMENTS_PER_MESSAGE ||
    !attachments.every((name) => typeof name === "string" && name.length > 0 && name.length <= 255)
  ) {
    return new Response("Invalid attachments", { status: 400 });
  }

  const owned = await requireOwnedSession(id);
  if (!owned) {
    return new Response("Session not found", { status: 404 });
  }
  setContextUserId(owned.user.email);

  // The message that starts the session (the start view's, held for the
  // recording answer) was written for an empty conversation. One that has
  // begun meanwhile, in another tab, or has a reply on its way, does not get
  // it: the chat that sent it puts the words back in its field. The session
  // is read here, so a tab that has not read the page again cannot add it.
  if (body?.opening === true && ((owned.session.messages?.length ?? 0) > 0 || owned.session.pendingTurn)) {
    return Response.json({ error: "conversation_begun" }, { status: 409 });
  }

  // Read the locale before the agent call, not after it: it is what pins the
  // agent's reply language. The whole chain already existed — the client sends
  // it, wizard_api accepts it, the bootstrap prompt uses it — and this call was
  // the one place that never passed it, so the agent chose its own language.
  const { locale, t } = await getI18n();

  // When the wizard_api agent chat endpoint (#29 backend) is live, proxy the
  // message to it and stream the reply straight through. wizard_api persists the
  // exchange. A failure is a failure: it used to fall through to the mock reply
  // below, which was then stored in the transcript as the wizard's answer. The
  // mock is for local dev without wizard_api only.
  if (wizardAgentChatEnabled()) {
    const json = { "Content-Type": "application/json" };
    try {
      const ownKey = await readOwnKey(owned.user.email);
      if (ownKey && (await getProfile())?.own_key.allowed === false) {
        // Kept from before the user's usage tier lost its own key: wizard_api
        // would refuse the message (own_key_not_allowed). The user removes the key.
        return Response.json({ error: "own_key_unavailable" }, { status: 422 });
      }
      if (ownKey && !(await getAgentHarnesses({ fresh: true })).includes(ownKey.harness)) {
        // An api that does not name the account's harness, such as an older one
        // or one without OpenCode, would ignore the account and answer on the
        // deployment's own: the turn is not sent.
        return Response.json({ error: "own_key_unavailable" }, { status: 422 });
      }
      const upstream = await openAgentChatStream(
        id,
        userMessage,
        locale,
        attachments as string[],
        ownKey,
        wake,
      );
      if (upstream.ok && upstream.body) {
        return new Response(upstream.body, { headers: SSE_HEADERS });
      }
      if (upstream.status === 409) {
        // The agent is still answering the previous message (#173 wake-up).
        return new Response(JSON.stringify({ error: "busy" }), { status: 409, headers: json });
      }
      if (upstream.status === 429) {
        // This user's own agents are all busy (agent_busy), or they are over the
        // per-minute message limit (chat_rate_limited). Retry-After goes along.
        const upstreamBody = await upstream.json().catch(() => ({}));
        const error =
          upstreamBody?.detail?.error === "chat_rate_limited" ? "rate_limited" : "agent_busy";
        const retryAfter = upstream.headers.get("Retry-After");
        return new Response(JSON.stringify({ error }), {
          status: 429,
          headers: retryAfter ? { ...json, "Retry-After": retryAfter } : json,
        });
      }
      if (upstream.status === 402) {
        // A usage cap is reached: whose it is (session, user, deployment) picks
        // the chat's message. Only a known scope is passed on.
        const upstreamBody = await upstream.json().catch(() => ({}));
        const scope = upstreamBody?.detail?.scope;
        return new Response(
          JSON.stringify({
            error: "usage_cap",
            scope: scope === "user" || scope === "deployment" ? scope : "session",
          }),
          { status: 402, headers: json },
        );
      }
      if (upstream.status === 403) {
        // The user's usage tier has no own key (own_key_not_allowed): to be removed.
        const upstreamBody = await upstream.clone().json().catch(() => ({}));
        if (upstreamBody?.detail?.error === "own_key_not_allowed") {
          return new Response(JSON.stringify({ error: "own_key_unavailable" }), { status: 422, headers: json });
        }
      }
      if (upstream.status === 410) {
        // Another page has told the wizard of the gate already.
        return new Response(JSON.stringify({ error: "wake_done" }), { status: 410, headers: json });
      }
      if (upstream.status === 422) {
        // A file the message names is no longer in the session.
        const upstreamBody = await upstream.json().catch(() => ({}));
        if (upstreamBody?.detail?.error === "attachment_not_found") {
          return new Response(JSON.stringify({ error: "attachment_missing" }), { status: 422, headers: json });
        }
      }
      let unavailable = false;
      if (upstream.status === 503) {
        // The user's own key needs OpenCode, which this wizard_api does not run:
        // to be changed, not waited for as a full house is.
        const upstreamBody = await upstream.clone().json().catch(() => ({}));
        if (upstreamBody?.detail?.error === "own_key_unavailable") {
          return new Response(JSON.stringify({ error: "own_key_unavailable" }), { status: 422, headers: json });
        }
        // The agent could not start: not a full house, which passes by itself.
        unavailable = upstreamBody?.detail?.error === "agent_unavailable";
      }
      if (upstream.status === 413 || upstream.status === 503) {
        // Too long, no free agent slot, or no agent at all: the chat says which,
        // and the gate wake-up tries again as it does for a busy agent.
        const error =
          upstream.status === 413 ? "too_long" : unavailable ? "agent_unavailable" : "capacity";
        return new Response(JSON.stringify({ error }), { status: upstream.status, headers: json });
      }
      logger.error(
        { traceId: getTraceId(), sessionId: id, status: upstream.status },
        "chat.post agent upstream returned non-ok",
      );
      return new Response(JSON.stringify({ error: "upstream", status: upstream.status }), {
        status: 502,
        headers: json,
      });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "chat.post agent upstream threw");
      return new Response(JSON.stringify({ error: "upstream" }), { status: 502, headers: json });
    }
  }

  // Local dev without wizard_api: a scripted reply so the UI can be exercised.
  const fullReply = await resolveChatReply(id, owned.session, userMessage, t);
  const tokens = toStreamTokens(fullReply);

  // The stop route reaches the reply through this handle (lib/mock-sessions).
  const reply = beginMockReply(id);
  const stream = new ReadableStream({
    async start(controller) {
      try {
        let written = "";
        for (const token of tokens) {
          if (req.signal.aborted) {
            controller.close();
            return;
          }
          if (reply.stopped) {
            // Stopped by the user: what was written so far is the reply, stored
            // as wizard_api stores a stopped one.
            const note = STOPPED_NOTE[locale];
            await postMessage(id, userMessage, withStoppedNote(written, note), note);
            controller.enqueue(sse({ stopped: true, tool: null }));
            controller.close();
            return;
          }
          controller.enqueue(sse({ delta: token }));
          written += token;
          await sleep(mockReplyPace());
        }
        // Persist the conversation so a reload shows the complete message.
        await postMessage(id, userMessage, fullReply);
        controller.enqueue(sse({ done: true }));
        controller.close();
      } catch (err) {
        logger.error(
          { traceId: getTraceId(), err, sessionId: id },
          "chat.post reply stream failed",
        );
        controller.enqueue(sse({ error: true }));
        controller.close();
      } finally {
        endMockReply(id, reply);
      }
    },
  });

  return new Response(stream, { headers: SSE_HEADERS });
});
