import { FailureCounter } from "@/lib/login-throttle";
import { proxyAuthEnabled } from "@/lib/proxy-auth";
import { devAuthActive } from "@/lib/supabase-auth";
import type { OwnAccount } from "@/lib/providers";
import { wizardApiEnabled } from "@/lib/wizard-api-client";

/** Anthropic's list of models: answers 200 to a key it accepts, spends no tokens. */
export const ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1";
const CHECK_TIMEOUT_MS = 15_000;

/**
 * The request that asks the account's provider whether it accepts the key: a list
 * of models, or OpenRouter's key status, which spends no tokens. Every host is
 * fixed here, except an Azure resource's, whose name lib/providers.ts has checked.
 */
export function keyCheckRequest(account: OwnAccount): { url: string; headers: Record<string, string> } {
  const bearer = { authorization: `Bearer ${account.key}` };
  switch (account.provider) {
    case "anthropic":
      return { url: ANTHROPIC_MODELS_URL, headers: { "x-api-key": account.key, "anthropic-version": "2023-06-01" } };
    case "openai":
      return { url: "https://api.openai.com/v1/models", headers: bearer };
    case "google":
      return {
        url: "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1",
        headers: { "x-goog-api-key": account.key },
      };
    case "azure":
      return {
        url: `https://${account.resource}.openai.azure.com/openai/v1/models`,
        headers: { "api-key": account.key },
      };
    case "openrouter":
      return { url: "https://openrouter.ai/api/v1/key", headers: bearer };
    case "mistral":
      return { url: "https://api.mistral.ai/v1/models", headers: bearer };
    case "groq":
      return { url: "https://api.groq.com/openai/v1/models", headers: bearer };
    case "xai":
      return { url: "https://api.x.ai/v1/models", headers: bearer };
    case "deepseek":
      return { url: "https://api.deepseek.com/models", headers: bearer };
    case "aitta":
      return { url: "https://aitta-api.csc.fi/openai/v1/models", headers: bearer };
  }
}

export type OwnKeyVerdict = "ok" | "refused" | "unreachable";

let refusals: FailureCounter | null = null;

/**
 * Keys a provider refused, per account. After as many as a sign-in may fail
 * (`DEFAULT_THROTTLE` in lib/login-throttle), the account is refused a while
 * before a provider is asked: the check is not a way to try out many keys.
 * In-memory, as the sign-in counter, for the one web replica.
 */
export function ownKeyRefusals(): FailureCounter {
  refusals ??= new FailureCounter();
  return refusals;
}

/** Tests only: start from an empty counter. */
export function resetOwnKeyRefusals(): void {
  refusals = null;
}

/**
 * Asks the account's provider whether it accepts its key, before the browser
 * keeps it. Neither the key nor the provider's answer is logged. In the in-memory
 * mock store that the E2E runs use (dev login, no wizard_api) nothing calls a
 * model, so a key of the right form is taken without asking.
 *
 * Whether the model the user named exists is not asked: the lists differ by
 * provider and are paged. A model the provider does not have ends the first
 * reply with the same message as a refused key.
 */
export async function checkOwnKey(
  account: OwnAccount,
  fetcher: typeof fetch = fetch,
): Promise<OwnKeyVerdict> {
  if (devAuthActive() && !proxyAuthEnabled() && !wizardApiEnabled()) return "ok";
  const { url, headers } = keyCheckRequest(account);
  try {
    const res = await fetcher(url, {
      headers,
      cache: "no-store",
      redirect: "error",
      signal: AbortSignal.timeout(CHECK_TIMEOUT_MS),
    });
    // A GET of a list has nothing else to be wrong about: Google and xAI answer a
    // key they do not know with 400.
    if (res.status === 400 || res.status === 401 || res.status === 403) return "refused";
    return res.ok ? "ok" : "unreachable";
  } catch {
    return "unreachable";
  }
}
