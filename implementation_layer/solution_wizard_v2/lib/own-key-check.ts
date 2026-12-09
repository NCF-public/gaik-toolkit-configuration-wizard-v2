import { proxyAuthEnabled } from "@/lib/proxy-auth";
import { devAuthActive } from "@/lib/supabase-auth";
import { wizardApiEnabled } from "@/lib/wizard-api-client";

/** Anthropic's list of models: answers 200 to a key it accepts, spends no tokens. */
export const ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1";
const CHECK_TIMEOUT_MS = 15_000;

export type OwnKeyVerdict = "ok" | "refused" | "unreachable";

/**
 * Asks Anthropic whether it accepts `key`, before the browser keeps it. Neither
 * the key nor Anthropic's answer is logged. In the in-memory mock store that the
 * E2E runs use (dev login, no wizard_api) nothing calls a model, so a key of the
 * right form is taken without asking.
 */
export async function checkOwnKey(
  key: string,
  fetcher: typeof fetch = fetch,
): Promise<OwnKeyVerdict> {
  if (devAuthActive() && !proxyAuthEnabled() && !wizardApiEnabled()) return "ok";
  try {
    const res = await fetcher(ANTHROPIC_MODELS_URL, {
      headers: { "x-api-key": key, "anthropic-version": "2023-06-01" },
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
    });
    if (res.status === 401 || res.status === 403) return "refused";
    return res.ok ? "ok" : "unreachable";
  } catch {
    return "unreachable";
  }
}
