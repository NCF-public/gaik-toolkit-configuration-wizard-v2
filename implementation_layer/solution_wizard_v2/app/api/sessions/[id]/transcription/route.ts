// The service that transcribes a session's recordings.
//
// GET: the services this session's test runs may use and the one they use.
// PUT {"service": "<id>"}: the user's choice. wizard_api owns the list and
// refuses a service the solution may not use (409).

import { NextRequest } from "next/server";
import { audit } from "@/lib/audit";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { relayError, unreachableResponse } from "@/lib/safe-error";
import { requireOwnedSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { apiChooseTranscription, apiGetTranscription } from "@/lib/wizard-api-client";

export const dynamic = "force-dynamic";

type Params = { params: Promise<{ id: string }> };

async function relay(id: string, call: () => Promise<Response>): Promise<Response> {
  let upstream: Response;
  try {
    upstream = await call();
  } catch (err) {
    logger.error({ traceId: getTraceId(), err, sessionId: id }, "transcription upstream failed");
    return unreachableResponse();
  }
  if (!upstream.ok) return relayError(upstream);
  return new Response(await upstream.text(), { headers: { "Content-Type": "application/json" } });
}

export const GET = withLogging("session.transcription.read", async (_req: NextRequest, { params }: Params) => {
  const { id } = await params;
  const owned = await requireOwnedSession(id);
  if (!owned) return new Response("Session not found", { status: 404 });
  setContextUserId(owned.user.email);
  return relay(id, () => apiGetTranscription(id));
});

export const PUT = withLogging("session.transcription.choose", async (req: NextRequest, { params }: Params) => {
  const { id } = await params;
  const owned = await requireOwnedSession(id);
  if (!owned) return new Response("Session not found", { status: 404 });
  setContextUserId(owned.user.email);
  const body = (await req.json().catch(() => null)) as { service?: unknown } | null;
  const service = body?.service;
  if (typeof service !== "string" || !/^[a-z0-9]{1,20}$/.test(service)) {
    return Response.json({ error: "invalid_service" }, { status: 400 });
  }
  const answer = await relay(id, () => apiChooseTranscription(id, service));
  audit("session.transcription", {
    actor: owned.user.email,
    resource: { type: "session", id },
    traceId: getTraceId(),
    outcome: answer.ok ? "success" : "denied",
    service,
  });
  return answer;
});
