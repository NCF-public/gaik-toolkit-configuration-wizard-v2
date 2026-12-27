"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

const RETRY_MS = 5000;

/**
 * Shown in place of a session while wizard_api does not answer (it restarts, say):
 * the session may well be there, so the page does not call it missing. It asks
 * again by itself, and the session opens once the API answers.
 */
export function SessionUnavailable({ title, hint }: { title: string; hint: string }) {
  const router = useRouter();
  useEffect(() => {
    const timer = setInterval(() => {
      if (!document.hidden) router.refresh();
    }, RETRY_MS);
    return () => clearInterval(timer);
  }, [router]);
  return (
    <main
      id="main-content"
      className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2 overflow-y-auto bg-surface px-4 pb-[10dvh] text-center"
    >
      <h1 className="text-lg font-semibold tracking-tight text-text">{title}</h1>
      <p role="status" className="text-sm text-text-secondary">
        {hint}
      </p>
    </main>
  );
}
