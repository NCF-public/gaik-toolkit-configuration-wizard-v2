// The session's run ratings (M4, lib/run-rating.ts), for a PoC tab that shows
// the thumb a run was given again after a reload. Each is passed on in
// wizard_api's shape and nothing else of it; mock mode keeps none.

import { NextRequest } from "next/server";
import { requireOwnedSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { apiListRatings, wizardApiEnabled } from "@/lib/wizard-api-client";
import { ratingJson, ratingsByRun } from "@/lib/run-rating";

export const dynamic = "force-dynamic";

const NO_STORE = { "Cache-Control": "no-store" };

export const GET = withLogging(
  "poc.run.ratings",
  async (
    _req: NextRequest,
    { params }: { params: Promise<{ id: string }> },
  ) => {
    const { id } = await params;
    const owned = await requireOwnedSession(id);
    if (!owned) return new Response("Session not found", { status: 404 });
    setContextUserId(owned.user.email);

    if (!wizardApiEnabled()) return Response.json([], { headers: NO_STORE });
    try {
      const upstream = await apiListRatings(id);
      if (!upstream.ok) {
        return Response.json(
          { error: upstream.status === 404 ? "not_found" : "upstream" },
          { status: upstream.status === 404 ? 404 : 502 },
        );
      }
      const byRun = ratingsByRun(await upstream.json().catch(() => null));
      return Response.json(Object.values(byRun).map(ratingJson), { headers: NO_STORE });
    } catch (err) {
      logger.error(
        { traceId: getTraceId(), sessionId: id, err: err instanceof Error ? err.name : "unknown" },
        "poc.run.ratings failed",
      );
      return Response.json({ error: "upstream" }, { status: 502 });
    }
  },
);
