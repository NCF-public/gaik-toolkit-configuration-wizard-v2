// The user's thumb on one PoC test run, with an optional comment (M4,
// lib/run-rating.ts). wizard_api keeps it against the session's blueprint
// version, with phone numbers and e-mail addresses taken out of the comment,
// and answers with what it kept; rating the run again replaces it.
//
// The body is checked here before it leaves: a thumb up or down, and a comment
// of at most RATING_COMMENT_MAX characters (422 otherwise). The comment is
// never logged: not here, and not by withLogging, which logs no body.
//
// 201: the rating as kept. 409 `rating_not_asked`: the session's user did not
// allow storing, so nothing is asked or kept. 404: not the user's session, or
// a run the api does not know. 429: too many, try later. Upstream text never
// reaches the page: only these codes.
//
// Mock mode has no runs to rate and nowhere to keep one: in a session whose
// user allowed storing it answers as wizard_api would and keeps nothing.
//
// DELETE takes the rating back: 204, also for a run that had none; 409, 404 and
// 429 as above.

import { NextRequest } from "next/server";
import { requireOwnedSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { apiRateRun, apiRemoveRating, wizardApiEnabled } from "@/lib/wizard-api-client";
import { RATING_NOT_ASKED, ratingBody, ratingJson, runRating } from "@/lib/run-rating";

export const dynamic = "force-dynamic";

const NO_STORE = { "Cache-Control": "no-store" };

export const POST = withLogging(
  "poc.run.rating",
  async (
    req: NextRequest,
    { params }: { params: Promise<{ id: string; runId: string }> },
  ) => {
    const { id, runId } = await params;
    const owned = await requireOwnedSession(id);
    if (!owned) return new Response("Session not found", { status: 404 });
    setContextUserId(owned.user.email);

    const body = ratingBody(await req.json().catch(() => null));
    if (!body) return Response.json({ error: "invalid_rating" }, { status: 422 });

    if (!wizardApiEnabled()) {
      if (owned.session.recording !== "stored") {
        return Response.json({ error: RATING_NOT_ASKED }, { status: 409 });
      }
      return Response.json(
        ratingJson({
          runId,
          ...body,
          blueprintVersion: owned.session.activeVersion ?? null,
          ratedAt: new Date().toISOString(),
        }),
        { status: 201, headers: NO_STORE },
      );
    }

    try {
      const upstream = await apiRateRun(id, runId, body);
      if (upstream.ok) {
        const rating = runRating(await upstream.json().catch(() => null));
        if (!rating) return Response.json({ error: "upstream" }, { status: 502 });
        return Response.json(ratingJson(rating), { status: 201, headers: NO_STORE });
      }
      if (upstream.status === 409) return Response.json({ error: RATING_NOT_ASKED }, { status: 409 });
      if (upstream.status === 404) return Response.json({ error: "run_not_found" }, { status: 404 });
      if (upstream.status === 422) return Response.json({ error: "invalid_rating" }, { status: 422 });
      if (upstream.status === 429) {
        const retry = upstream.headers.get("Retry-After");
        return Response.json(
          { error: "rate_limited" },
          { status: 429, headers: retry ? { "Retry-After": retry } : {} },
        );
      }
      // The status only: the body may echo what was sent.
      logger.error(
        { traceId: getTraceId(), sessionId: id, runId, upstreamStatus: upstream.status },
        "poc.run.rating upstream refused",
      );
      return Response.json({ error: "upstream" }, { status: 502 });
    } catch (err) {
      // The error's class and message, not the request it carried.
      logger.error(
        { traceId: getTraceId(), sessionId: id, runId, err: err instanceof Error ? err.name : "unknown" },
        "poc.run.rating failed",
      );
      return Response.json({ error: "upstream" }, { status: 502 });
    }
  },
);

export const DELETE = withLogging(
  "poc.run.rating.remove",
  async (
    _req: NextRequest,
    { params }: { params: Promise<{ id: string; runId: string }> },
  ) => {
    const { id, runId } = await params;
    const owned = await requireOwnedSession(id);
    if (!owned) return new Response("Session not found", { status: 404 });
    setContextUserId(owned.user.email);

    if (!wizardApiEnabled()) {
      if (owned.session.recording !== "stored") {
        return Response.json({ error: RATING_NOT_ASKED }, { status: 409 });
      }
      return new Response(null, { status: 204 });
    }

    try {
      const upstream = await apiRemoveRating(id, runId);
      if (upstream.status === 204 || upstream.ok) return new Response(null, { status: 204 });
      if (upstream.status === 409) return Response.json({ error: RATING_NOT_ASKED }, { status: 409 });
      if (upstream.status === 404) return Response.json({ error: "run_not_found" }, { status: 404 });
      if (upstream.status === 429) {
        const retry = upstream.headers.get("Retry-After");
        return Response.json(
          { error: "rate_limited" },
          { status: 429, headers: retry ? { "Retry-After": retry } : {} },
        );
      }
      logger.error(
        { traceId: getTraceId(), sessionId: id, runId, upstreamStatus: upstream.status },
        "poc.run.rating.remove upstream refused",
      );
      return Response.json({ error: "upstream" }, { status: 502 });
    } catch (err) {
      logger.error(
        { traceId: getTraceId(), sessionId: id, runId, err: err instanceof Error ? err.name : "unknown" },
        "poc.run.rating.remove failed",
      );
      return Response.json({ error: "upstream" }, { status: 502 });
    }
  },
);
