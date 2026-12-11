// The model providers a user can bring their own API key for. The same table is in
// wizard_api (wizard_api/own_key.py, PROVIDERS): ids, key formats and default models
// must match, which lib/providers.test.ts checks against that file.
//
// Anthropic runs on Claude Code by default; every provider runs on OpenCode, which
// the api offers only when its image has it (`/health`, agent_harnesses).

export const PROVIDER_IDS = [
  "anthropic",
  "openai",
  "google",
  "azure",
  "openrouter",
  "mistral",
  "groq",
  "xai",
  "deepseek",
] as const;

export type ProviderId = (typeof PROVIDER_IDS)[number];
export type Harness = "claude-code" | "opencode";

export type Provider = {
  id: ProviderId;
  label: string;
  /** The form of the provider's API keys. No key holds a quote or a backslash. */
  keyFormat: RegExp;
  /** What the key field shows before anything is typed. */
  placeholder: string;
  /** The model the agent runs on when the user names none (models.dev ids). */
  defaultModel: string;
  /** Where the provider's console makes a key. */
  keysUrl: string;
};

export const PROVIDERS: Record<ProviderId, Provider> = {
  anthropic: {
    id: "anthropic",
    label: "Anthropic",
    keyFormat: /^sk-ant-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-ant-…",
    defaultModel: "claude-sonnet-5-5",
    keysUrl: "https://platform.claude.com/settings/keys",
  },
  openai: {
    id: "openai",
    label: "OpenAI",
    keyFormat: /^sk-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-…",
    defaultModel: "gpt-6.2-sol",
    keysUrl: "https://platform.openai.com/api-keys",
  },
  google: {
    id: "google",
    label: "Google",
    keyFormat: /^[A-Za-z0-9_-]{30,250}$/,
    placeholder: "AIza…",
    defaultModel: "gemini-4-hydrogen",
    keysUrl: "https://aistudio.google.com/apikey",
  },
  azure: {
    id: "azure",
    label: "Azure OpenAI",
    keyFormat: /^[A-Za-z0-9]{32,128}$/,
    placeholder: "",
    defaultModel: "gpt-6.2-sol",
    keysUrl: "https://ai.azure.com/",
  },
  openrouter: {
    id: "openrouter",
    label: "OpenRouter",
    keyFormat: /^sk-or-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-or-…",
    defaultModel: "anthropic/claude-sonnet-5.5",
    keysUrl: "https://openrouter.ai/settings/keys",
  },
  mistral: {
    id: "mistral",
    label: "Mistral",
    keyFormat: /^[A-Za-z0-9]{24,128}$/,
    placeholder: "",
    defaultModel: "mistral-large-4",
    keysUrl: "https://console.mistral.ai/api-keys",
  },
  groq: {
    id: "groq",
    label: "Groq",
    keyFormat: /^gsk_[A-Za-z0-9]{20,250}$/,
    placeholder: "gsk_…",
    defaultModel: "openai/gpt-oss-120b",
    keysUrl: "https://console.groq.com/keys",
  },
  xai: {
    id: "xai",
    label: "xAI",
    keyFormat: /^xai-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "xai-…",
    defaultModel: "grok-4.7",
    keysUrl: "https://console.x.ai/",
  },
  deepseek: {
    id: "deepseek",
    label: "DeepSeek",
    keyFormat: /^sk-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-…",
    defaultModel: "deepseek-v4-pro",
    keysUrl: "https://platform.deepseek.com/api_keys",
  },
};

/** A model id as the providers write them; an Azure deployment name too. */
export const MODEL_FORMAT = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/;
/** An Azure OpenAI resource name: the first label of <name>.openai.azure.com. */
export const RESOURCE_FORMAT = /^[a-z0-9][a-z0-9-]{1,62}$/;

export function isProviderId(value: unknown): value is ProviderId {
  return typeof value === "string" && (PROVIDER_IDS as readonly string[]).includes(value);
}

/** The harness a provider's key runs on when the user chooses none. */
export function defaultHarness(provider: ProviderId): Harness {
  return provider === "anthropic" ? "claude-code" : "opencode";
}

/**
 * A user's own model account: what the cookie keeps and each chat message carries.
 * `model` and `resource` are absent when the user named none.
 */
export type OwnAccount = {
  provider: ProviderId;
  key: string;
  model?: string;
  harness: Harness;
  /** Azure OpenAI only: the resource the deployment is in. */
  resource?: string;
};

/** What the page may know of a user's own account: never the key, only its end. */
export type OwnKeySummary = {
  provider: ProviderId;
  tail: string;
  harness: Harness;
  model?: string;
};

export type AccountProblem = "format" | "model" | "resource" | "harness";

/** Checks an account's form, as wizard_api will (wizard_api/own_key.py), or says what is wrong. */
export function accountProblem(account: OwnAccount): AccountProblem | null {
  const provider = PROVIDERS[account.provider];
  if (!provider || !provider.keyFormat.test(account.key)) return "format";
  if (account.model !== undefined && !MODEL_FORMAT.test(account.model)) return "model";
  if (account.provider === "azure") {
    if (!account.resource || !RESOURCE_FORMAT.test(account.resource)) return "resource";
  } else if (account.resource !== undefined) return "resource";
  if (account.harness === "claude-code" && account.provider !== "anthropic") return "harness";
  if (account.harness !== "claude-code" && account.harness !== "opencode") return "harness";
  return null;
}

/** The headers that carry an account to wizard_api (wizard_api/own_key.py). */
export function accountHeaders(account: OwnAccount): Record<string, string> {
  return {
    "X-Wizard-Agent-Provider": account.provider,
    "X-Wizard-Agent-Key": account.key,
    "X-Wizard-Agent-Harness": account.harness,
    ...(account.model ? { "X-Wizard-Agent-Model": account.model } : {}),
    ...(account.resource ? { "X-Wizard-Agent-Resource": account.resource } : {}),
    // A wizard_api from before the other providers reads only this one: while one
    // is still rolled out, an Anthropic key on Claude Code still runs the agent there
    // rather than the deployment's own account.
    ...(account.provider === "anthropic" && account.harness === "claude-code"
      ? { "X-Wizard-Anthropic-Key": account.key }
      : {}),
  };
}
