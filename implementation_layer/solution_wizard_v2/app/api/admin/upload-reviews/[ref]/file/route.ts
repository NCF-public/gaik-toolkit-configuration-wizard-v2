// A refused file for the admin who reviews it, saved as a file and never shown
// in the page. wizard_api checks the admin again and logs that it was opened.

import type { NextRequest } from "next/server";
import { logger } from "@/lib/logger";
import { getAdminProfile } from "@/lib/profile";
import { getTraceId } from "@/lib/request-context";
import { unreachableResponse } from "@/lib/safe-error";
import { isReference } from "@/lib/upload-review";
import { withLogging } from "@/lib/with-logging";
import { apiReadUploadReview } from "@/lib/wizard-api-client";

export const dynamic = "force-dynamic";

export const GET = withLogging(
  "upload.review.file",
  async (_req: NextRequest, { params }: { params: Promise<{ ref: string }> }) => {
    const { ref } = await params;
    if (!(await getAdminProfile()) || !isReference(ref)) return new Response("Not found", { status: 404 });
    try {
      const upstream = await apiReadUploadReview(ref);
      if (!upstream.ok) return new Response("Not found", { status: upstream.status === 404 ? 404 : 502 });
      const given = upstream.headers.get("content-disposition") ?? "";
      return new Response(upstream.body, {
        headers: {
          "Content-Type": "application/octet-stream",
          "Content-Disposition": given.startsWith("attachment") ? given : `attachment; filename="${ref}"`,
          "X-Content-Type-Options": "nosniff",
          "Cache-Control": "no-store",
        },
      });
    } catch (err) {
      logger.error({ traceId: getTraceId(), err }, "upload.review.file failed");
      return unreachableResponse();
    }
  },
);
