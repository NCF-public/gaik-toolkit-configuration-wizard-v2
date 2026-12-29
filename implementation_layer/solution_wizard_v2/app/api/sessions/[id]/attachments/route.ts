// The files for the next chat message (wizard_api `chat_attachments`): POST
// adds one, GET lists those no message took yet (the field's chips after a
// reload), DELETE takes one off before it is sent. wizard_api owns the rules
// (the name, the type from its bytes, the malware and content checks, an image's metadata,
// the session's limit); this route checks the size before the body is read and
// words a refusal in the page's language. A file's name travels in a body,
// never in a path, which is logged. Without wizard_api (local development) a
// file is taken as it is and kept nowhere.

import { NextRequest } from "next/server";
import { getI18n } from "@/lib/i18n";
import { CASE_STRINGS } from "@/lib/case-strings";
import { requireOwnedSession } from "@/lib/session-access";
import { maintenanceRefusal } from "@/lib/maintenance-route";
import { withLogging } from "@/lib/with-logging";
import { audit } from "@/lib/audit";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import {
  wizardAgentChatEnabled,
  apiDeleteAttachment,
  apiListAttachments,
  apiUploadAttachment,
} from "@/lib/wizard-api-client";
import { declaredLengthProblem, fileSizeProblem } from "@/lib/upload-limits";
import { personalDataFound } from "@/lib/personal-data";
import { refusalReference } from "@/lib/upload-review";
import { isCrossSiteWrite } from "@/lib/same-origin";
import { unreachableResponse } from "@/lib/safe-error";
import {
  MAX_ATTACHMENT_BYTES,
  attachmentRefusalText,
  attachmentTypeAccepted,
  parseDrafts,
} from "@/lib/chat-attachments";

export const dynamic = "force-dynamic";

export const POST = withLogging(
  "chat.attachment.upload",
  async (req: NextRequest, { params }: { params: Promise<{ id: string }> }) => {
    // The proxy does not see this route (see its matcher), so the cross-site
    // check it does for every other write happens here.
    if (isCrossSiteWrite(req)) return new Response("Cross-site request refused", { status: 403 });
    const { id } = await params;
    // Maintenance mode, which the proxy cannot apply here: before the session
    // lookup, which asks wizard_api (lib/maintenance-route).
    const closed = await maintenanceRefusal(req.nextUrl.pathname);
    if (closed) return closed;
    const owned = await requireOwnedSession(id);
    if (!owned) {
      return new Response("Session not found", { status: 404 });
    }
    setContextUserId(owned.user.email);
    const { locale, t } = await getI18n();
    const s = CASE_STRINGS[locale];
    const refuse = (status: number, body: unknown) => {
      // A content check refusal's reference: the user can ask for a review by it.
      const reference = refusalReference(body);
      return Response.json(
        {
          error: "attachment_refused",
          message: attachmentRefusalText(status, body, s, t.chatAttach),
          ...(reference ? { reference } : {}),
        },
        { status },
      );
    };

    // Settled before the body is read, since formData() buffers it whole (#297).
    const declared = declaredLengthProblem(req.headers.get("content-length"), MAX_ATTACHMENT_BYTES);
    if (declared) return refuse(declared.status, declared.status === 413 ? { detail: { error: "input_too_large" } } : null);
    let file: File | null = null;
    try {
      const entry = (await req.formData()).get("file");
      file = entry instanceof File ? entry : null;
    } catch {
      file = null;
    }
    if (!file) {
      return Response.json({ error: "attachment_refused", message: t.chatAttach.failed }, { status: 400 });
    }
    const size = fileSizeProblem(file.size, MAX_ATTACHMENT_BYTES);
    if (size) return refuse(size.status, { detail: { error: "input_too_large" } });

    if (!wizardAgentChatEnabled()) {
      // Local development: the chat's mock reply reads no file.
      if (!attachmentTypeAccepted(file.name)) {
        return refuse(415, { detail: { error: "input_type_not_accepted", message: "" } });
      }
      return Response.json({ name: file.name, bytes: file.size }, { status: 201 });
    }

    try {
      const form = new FormData();
      form.append("file", file, file.name);
      const upstream = await apiUploadAttachment(id, form);
      if (!upstream.ok) {
        const body = await upstream.json().catch(() => null);
        return refuse(upstream.status >= 500 && upstream.status !== 503 ? 502 : upstream.status, body);
      }
      const body = (await upstream.json().catch(() => ({}))) as { name?: unknown; bytes?: unknown };
      const found = personalDataFound(body);
      audit("chat.attachment.upload", {
        actor: owned.user.email,
        resource: { type: "session", id },
        outcome: "success",
        action: `${file.size} B`,
      });
      return Response.json(
        { name: body.name, bytes: body.bytes, ...(found ? { personal_data: { found } } : {}) },
        { status: 201 },
      );
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "chat.attachment.upload failed");
      return unreachableResponse();
    }
  },
);

export const GET = withLogging(
  "chat.attachment.list",
  async (req: NextRequest, { params }: { params: Promise<{ id: string }> }) => {
    const { id } = await params;
    // Maintenance mode, as for the upload.
    const closed = await maintenanceRefusal(req.nextUrl.pathname);
    if (closed) return closed;
    const owned = await requireOwnedSession(id);
    if (!owned) {
      return new Response("Session not found", { status: 404 });
    }
    setContextUserId(owned.user.email);
    // Local development keeps no attached file.
    if (!wizardAgentChatEnabled()) return Response.json({ files: [] });
    try {
      const upstream = await apiListAttachments(id);
      if (!upstream.ok) return Response.json({ files: [] }, { status: 502 });
      const files = parseDrafts(await upstream.json().catch(() => null));
      return Response.json({ files }, { headers: { "Cache-Control": "no-store" } });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "chat.attachment.list failed");
      return unreachableResponse();
    }
  },
);

export const DELETE = withLogging(
  "chat.attachment.delete",
  async (req: NextRequest, { params }: { params: Promise<{ id: string }> }) => {
    // The proxy does not see this path (see its matcher).
    if (isCrossSiteWrite(req)) return new Response("Cross-site request refused", { status: 403 });
    const { id } = await params;
    // Maintenance mode, as for the upload.
    const closed = await maintenanceRefusal(req.nextUrl.pathname);
    if (closed) return closed;
    const owned = await requireOwnedSession(id);
    if (!owned) {
      return new Response("Session not found", { status: 404 });
    }
    setContextUserId(owned.user.email);
    const body = (await req.json().catch(() => null)) as { name?: unknown } | null;
    const name = typeof body?.name === "string" ? body.name : "";
    if (!name || name.length > 255) return new Response(null, { status: 400 });
    // Local development keeps no attached file.
    if (!wizardAgentChatEnabled()) return new Response(null, { status: 204 });
    try {
      const upstream = await apiDeleteAttachment(id, name);
      if (upstream.status === 204) {
        // No file name: it can carry personal data.
        audit("chat.attachment.delete", {
          actor: owned.user.email,
          resource: { type: "session", id },
          outcome: "success",
        });
        return new Response(null, { status: 204 });
      }
      // 409: a message took the file, and it stays with that message.
      const status = upstream.status === 404 || upstream.status === 409 ? upstream.status : 502;
      return new Response(null, { status });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "chat.attachment.delete failed");
      return new Response(null, { status: 502 });
    }
  },
);
