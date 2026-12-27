// What changed in the PoC package since the latest test run was started, for
// the PoC tab to show before the next one. wizard_api compares the files; this
// route checks who may read the session and passes the answer on.

import { NextRequest } from "next/server";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { relayError, unreachableResponse } from "@/lib/safe-error";
import { requireReadableSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { apiGetPocChanges, wizardApiEnabled } from "@/lib/wizard-api-client";

export const dynamic = "force-dynamic";

const NO_STORE = { "Cache-Control": "no-store" };

export const GET = withLogging(
  "poc.changes",
  async (_req: NextRequest, { params }: { params: Promise<{ id: string }> }) => {
    const { id } = await params;
    const readable = await requireReadableSession(id);
    if (!readable) return new Response("Session not found", { status: 404 });
    setContextUserId(readable.user.email);

    // The mock store keeps one package and runs nothing.
    if (!wizardApiEnabled()) return Response.json({ compared: false, files: [] }, { headers: NO_STORE });
    let upstream: Response;
    try {
      upstream = await apiGetPocChanges(id);
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "poc.changes failed");
      return unreachableResponse();
    }
    if (!upstream.ok) return relayError(upstream);
    return new Response(await upstream.text(), { headers: { "Content-Type": "application/json", ...NO_STORE } });
  },
);
