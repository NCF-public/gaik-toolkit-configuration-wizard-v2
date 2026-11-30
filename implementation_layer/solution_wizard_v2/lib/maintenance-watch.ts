// The browser's side of maintenance mode (lib/maintenance): once the mode is
// on, an open page's next API call gets 503 with this header, and the page
// reloads into the maintenance page instead of showing an error. Kept apart
// from lib/maintenance so the client bundle does not pull in next/server.

/** Header on every refusal the maintenance gate sends. */
export const MAINTENANCE_HEADER = "x-wizard-maintenance";

/** True for a response the maintenance gate sent. */
export function isMaintenanceResponse(response: { status: number; headers: Headers }): boolean {
  return response.status === 503 && response.headers.get(MAINTENANCE_HEADER) === "on";
}

type FetchHost = { fetch: typeof fetch; location?: { origin: string } };

/**
 * True for a call to this app's API. Only these count as the break beginning:
 * a page prefetch (a link's `?_rsc=`) is refused too, and on a page that stays
 * open (/privacy) reloading for it would prefetch again after the reload.
 */
export function isApiCall(input: Parameters<typeof fetch>[0], origin: string): boolean {
  let raw: string;
  if (typeof input === "string") raw = input;
  else if (input instanceof URL) raw = input.href;
  else raw = input.url;
  try {
    const url = new URL(raw, origin);
    return url.origin === origin && url.pathname.startsWith("/api/");
  } catch {
    return false;
  }
}

/** The parts of a form field that tell whether it holds text the user typed. */
type FieldLike = { value: string; disabled?: boolean; readOnly?: boolean };

/**
 * True when one of the fields holds text not yet sent: a reload would lose it
 * (the chat keeps its message in React state only). The page then asks before
 * it reloads instead of reloading at once.
 */
export function hasUnsentText(fields: Iterable<FieldLike>): boolean {
  for (const field of fields) {
    if (field.disabled || field.readOnly) continue;
    if (field.value.trim()) return true;
  }
  return false;
}

const WATCHED = Symbol.for("gaik.wizard.maintenanceWatch");

/**
 * Wraps `host.fetch` so that a maintenance refusal of an API call calls
 * `onMaintenance`, once.
 * The response still goes back to the caller unchanged. Installing twice (a
 * remount) wraps only once. Returns a function that puts the original back.
 */
export function watchForMaintenance(host: FetchHost, onMaintenance: () => void): () => void {
  const current = host.fetch as typeof fetch & { [WATCHED]?: typeof fetch };
  if (current[WATCHED]) return () => {};
  const original = current;
  let fired = false;
  const origin = host.location?.origin ?? "http://localhost";
  const wrapped = (async (...args: Parameters<typeof fetch>) => {
    const response = await original(...args);
    if (!fired && isMaintenanceResponse(response) && isApiCall(args[0], origin)) {
      fired = true;
      onMaintenance();
    }
    return response;
  }) as typeof fetch & { [WATCHED]?: typeof fetch };
  wrapped[WATCHED] = original;
  host.fetch = wrapped;
  return () => {
    if (host.fetch === wrapped) host.fetch = original;
  };
}
