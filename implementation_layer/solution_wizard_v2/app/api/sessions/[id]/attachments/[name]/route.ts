// Take an attached file off the next message before it is sent: wizard_api
// removes it from the session (204), or says it has no such file (404).

import { NextRequest } from "next/server";
import { requireOwnedSession } from "@/lib/session-access";
import { withLogging } from "@/lib/with-logging";
import { audit } from "@/lib/audit";
import { logger } from "@/lib/logger";
import { getTraceId, setContextUserId } from "@/lib/request-context";
import { wizardAgentChatEnabled, apiDeleteAttachment } from "@/lib/wizard-api-client";

export const dynamic = "force-dynamic";

export const DELETE = withLogging(
  "chat.attachment.delete",
  async (_req: NextRequest, { params }: { params: Promise<{ id: string; name: string }> }) => {
    const { id, name } = await params;
    const owned = await requireOwnedSession(id);
    if (!owned) {
      return new Response("Session not found", { status: 404 });
    }
    setContextUserId(owned.user.email);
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
      return new Response(null, { status: upstream.status === 404 ? 404 : 502 });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err, sessionId: id }, "chat.attachment.delete failed");
      return new Response(null, { status: 502 });
    }
  },
);
