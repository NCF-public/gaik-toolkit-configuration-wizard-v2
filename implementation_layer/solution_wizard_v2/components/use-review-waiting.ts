"use client";

import { useSyncExternalStore } from "react";
import { reviewWaitingFor, reviewWaitingNow, subscribeResultStale, type ReviewWaiting } from "@/lib/poc-result-state";

/** The items of the test run that wait for the user's decision now (lib/poc-result-state). */
export function useReviewWaiting(sessionId: string, page: ReviewWaiting): ReviewWaiting {
  const tab = useSyncExternalStore(
    subscribeResultStale,
    () => reviewWaitingFor(sessionId),
    () => null,
  );
  return reviewWaitingNow(tab, page);
}
