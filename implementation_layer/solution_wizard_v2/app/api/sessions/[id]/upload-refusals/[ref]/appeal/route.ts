// A request for a person to review an upload the content check refused: the
// person's note and the same file again. wizard_api owns the rules (the same
// file, one request per refusal, a few a day, 50 MB) and keeps the file for the
// reviewer; this route relays its answers. Not in mock mode.

import { NextRequest } from "next/server";
import { requireOwnedSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { audit } from "@/lib/audit";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { wizardApiEnabled, apiAppealUploadRefusal } from "@/lib/wizard-api-client";
import { declaredLengthProblem, fileSizeProblem } from "@/lib/upload-limits";
import { isCrossSiteWrite } from "@/lib/same-origin";
import { relayError, unreachableResponse } from "@/lib/safe-error";
import { APPEAL_NOTE_MAX_CHARS, isReference } from "@/lib/upload-review";

export const dynamic = "force-dynamic";

export const POST = withLogging(
  "upload.appeal",
  async (req: NextRequest, { params }: { params: Promise<{ id: string; ref: string }> }) => {
    // The proxy does not see this route (see its matcher), so the
    // cross-site check it does for every other write happens here.
    if (isCrossSiteWrite(req)) return new Response("Cross-site request refused", { status: 403 });
    const { id, ref } = await params;
    const owned = await requireOwnedSession(id);
    if (!owned) {
      return new Response("Session not found", { status: 404 });
    }
    setContextUserId(owned.user.email);
    if (!isReference(ref)) return new Response("Refusal not found", { status: 404 });
    if (!wizardApiEnabled()) {
      return Response.json({ detail: "review is not available" }, { status: 404 });
    }

    // Settled before the body is read, since formData() buffers it whole (#297).
    const declared = declaredLengthProblem(req.headers.get("content-length"));
    if (declared) return Response.json({ detail: declared.detail }, { status: declared.status });
    let file: File | null = null;
    let note = "";
    try {
      const form = await req.formData();
      const entry = form.get("file");
      file = entry instanceof File ? entry : null;
      const given = form.get("note");
      // Line breaks as the api stores them, so the length is the one it measures.
      note = typeof given === "string" ? given.replace(/\r\n?/g, "\n") : "";
    } catch {
      file = null;
    }
    if (!file) {
      return Response.json({ detail: "send the refused file in the 'file' field" }, { status: 400 });
    }
    if (note.length > APPEAL_NOTE_MAX_CHARS) {
      return Response.json({ detail: `the note is longer than ${APPEAL_NOTE_MAX_CHARS} characters` }, { status: 400 });
    }
    const size = fileSizeProblem(file.size);
    if (size) return Response.json({ detail: size.detail }, { status: size.status });

    try {
      const upstreamForm = new FormData();
      upstreamForm.append("note", note);
      upstreamForm.append("file", file, file.name);
      const upstream = await apiAppealUploadRefusal(id, ref, upstreamForm);
      if (!upstream.ok) return relayError(upstream);
      const body = await upstream.json().catch(() => ({}));
      // The reference only: neither the note nor the file name goes to the audit log.
      audit("upload.appeal", {
        actor: owned.user.email,
        resource: { type: "session", id },
        outcome: "success",
        action: `review asked for ${ref}`,
      });
      return Response.json(body, { status: upstream.status });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "upload.appeal failed");
      return unreachableResponse();
    }
  },
);
