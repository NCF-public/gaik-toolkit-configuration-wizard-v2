"use client";

import { useSyncExternalStore } from "react";
import { reviewWaitingFor, reviewWaitingNow, subscribeResultStale } from "@/lib/poc-result-state";

/** How many items of the test run wait for the user's decision now (lib/poc-result-state). */
export function useReviewWaiting(sessionId: string, page: number): number {
  const tab = useSyncExternalStore(
    subscribeResultStale,
    () => reviewWaitingFor(sessionId),
    () => null,
  );
  return reviewWaitingNow(tab, page);
}
