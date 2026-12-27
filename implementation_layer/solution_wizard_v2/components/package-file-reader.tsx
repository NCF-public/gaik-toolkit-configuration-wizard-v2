"use client";

import { useState } from "react";

/** A file of the package, read when it is opened. */
export function PackageFileReader({ sessionId, path, failed }: { sessionId: string; path: string; failed: string }) {
  const [text, setText] = useState<string | null>(null);
  const read = async () => {
    if (text !== null) return;
    try {
      const res = await fetch(`/api/sessions/${encodeURIComponent(sessionId)}/poc/file?path=${encodeURIComponent(path)}`, {
        cache: "no-store",
      });
      const body = (await res.json()) as { content?: unknown };
      setText(res.ok && typeof body.content === "string" ? body.content : failed);
    } catch {
      setText(failed);
    }
  };
  return (
    <details onToggle={(e) => e.currentTarget.open && void read()} className="py-1.5">
      <summary className="cursor-pointer break-all font-mono text-xs text-text-secondary hover:text-text">{path}</summary>
      {text !== null && (
        <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-words rounded-md bg-surface-muted p-3 text-xs text-text">
          {text}
        </pre>
      )}
    </details>
  );
}
