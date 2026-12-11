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
  "aitta",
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
  /**
   * The models the dialog offers, most capable first: current ones with tool use,
   * as OpenCode's catalog (models.dev) lists them with their prices, so that the
   * spending limit counts them (CSC Aitta's have none). Empty for Azure OpenAI,
   * whose deployments are named by their owner.
   */
  models: { id: string; label: string; recommended?: true }[];
  /** Where the provider's console makes a key. */
  keysUrl: string;
};

export const PROVIDERS: Record<ProviderId, Provider> = {
  anthropic: {
    id: "anthropic",
    label: "Anthropic",
    keyFormat: /^sk-ant-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-ant-…",
    // The model the wizard runs on in production, and the one it is tested on.
    defaultModel: "claude-haiku-5-5",
    models: [
      { id: "claude-fable-5-2", label: "Claude Fable 5.2" },
      { id: "claude-opus-5-5", label: "Claude Opus 5.5" },
      { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5" },
      { id: "claude-haiku-5-5", label: "Claude Haiku 5.5", recommended: true },
    ],
    keysUrl: "https://platform.claude.com/settings/keys",
  },
  openai: {
    id: "openai",
    label: "OpenAI",
    keyFormat: /^sk-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-…",
    defaultModel: "gpt-6.2-sol",
    models: [
      { id: "gpt-6.2-astra", label: "GPT-6.2 Astra" },
      { id: "gpt-6.2-sol", label: "GPT-6.2 Sol" },
      { id: "gpt-6.1-terra", label: "GPT-6.1 Terra" },
      { id: "gpt-6-luna", label: "GPT-6 Luna" },
    ],
    keysUrl: "https://platform.openai.com/api-keys",
  },
  google: {
    id: "google",
    label: "Google",
    keyFormat: /^[A-Za-z0-9_-]{30,250}$/,
    placeholder: "AIza…",
    defaultModel: "gemini-4-hydrogen",
    models: [
      { id: "gemini-4-carbon", label: "Gemini 4 Carbon" },
      { id: "gemini-4-neon", label: "Gemini 4 Neon" },
      { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen" },
      { id: "gemini-3.8-flash", label: "Gemini 3.8 Flash" },
    ],
    keysUrl: "https://aistudio.google.com/apikey",
  },
  azure: {
    id: "azure",
    label: "Azure OpenAI",
    keyFormat: /^[A-Za-z0-9]{32,128}$/,
    placeholder: "",
    defaultModel: "gpt-6.2-sol",
    models: [],
    keysUrl: "https://ai.azure.com/",
  },
  openrouter: {
    id: "openrouter",
    label: "OpenRouter",
    keyFormat: /^sk-or-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-or-…",
    defaultModel: "anthropic/claude-sonnet-5.5",
    models: [
      { id: "anthropic/claude-opus-5.5", label: "Claude Opus 5.5" },
      { id: "anthropic/claude-sonnet-5.5", label: "Claude Sonnet 5.5" },
      { id: "openai/gpt-6.2-sol", label: "GPT-6.2 Sol" },
      { id: "google/gemini-4-neon", label: "Gemini 4 Neon" },
      { id: "x-ai/grok-4.7", label: "Grok 4.7" },
      { id: "moonshotai/kimi-k3.1-pro", label: "Kimi K3.1 Pro" },
      { id: "z-ai/glm-5.4", label: "GLM-5.4" },
      { id: "deepseek/deepseek-v4-pro", label: "DeepSeek V4 Pro" },
    ],
    keysUrl: "https://openrouter.ai/settings/keys",
  },
  mistral: {
    id: "mistral",
    label: "Mistral",
    keyFormat: /^[A-Za-z0-9]{24,128}$/,
    placeholder: "",
    defaultModel: "mistral-large-4",
    models: [
      { id: "mistral-large-4", label: "Mistral Large 4" },
      { id: "mistral-small-2603", label: "Mistral Small 4" },
    ],
    keysUrl: "https://console.mistral.ai/api-keys",
  },
  groq: {
    id: "groq",
    label: "Groq",
    keyFormat: /^gsk_[A-Za-z0-9]{20,250}$/,
    placeholder: "gsk_…",
    defaultModel: "openai/gpt-oss-120b",
    models: [
      { id: "openai/gpt-oss-120b", label: "GPT OSS 120B" },
      { id: "openai/gpt-oss-20b", label: "GPT OSS 20B" },
    ],
    keysUrl: "https://console.groq.com/keys",
  },
  xai: {
    id: "xai",
    label: "xAI",
    keyFormat: /^xai-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "xai-…",
    defaultModel: "grok-4.7",
    models: [
      { id: "grok-4.7", label: "Grok 4.7" },
      { id: "grok-4.6", label: "Grok 4.6" },
      { id: "grok-4.3", label: "Grok 4.3" },
    ],
    keysUrl: "https://console.x.ai/",
  },
  deepseek: {
    id: "deepseek",
    label: "DeepSeek",
    keyFormat: /^sk-[A-Za-z0-9_-]{20,250}$/,
    placeholder: "sk-…",
    defaultModel: "deepseek-v4-pro",
    models: [
      { id: "deepseek-v4-pro", label: "DeepSeek V4 Pro" },
      { id: "deepseek-flash", label: "DeepSeek V4.1 Flash" },
    ],
    keysUrl: "https://platform.deepseek.com/api_keys",
  },
  // CSC's OpenAI-compatible endpoint on LUMI, for users with a LUMI project. Its
  // models have no price in OpenCode's catalog, so the spending limit does not count them.
  aitta: {
    id: "aitta",
    label: "CSC Aitta",
    keyFormat: /^eyJ[A-Za-z0-9_-]{10,200}\.[A-Za-z0-9_-]{50,1600}\.[A-Za-z0-9_-]{40,700}$/,
    placeholder: "eyJ…",
    defaultModel: "openai/gpt-oss-120b",
    models: [
      { id: "openai/gpt-oss-120b", label: "GPT OSS 120B" },
      { id: "google/gemma-4-31b-it", label: "Gemma 4 31B" },
    ],
    keysUrl: "https://aitta-auth.csc.fi/myToken",
  },
};

/** A model id as the providers write them; an Azure deployment name too. */
export const MODEL_FORMAT = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$/;
/** An Azure OpenAI resource name: the first label of <name>.openai.azure.com. */
export const RESOURCE_FORMAT = /^[a-z0-9][a-z0-9-]{1,62}$/;

/**
 * Whose model it is, for its mark: a router's or a host's model names its maker
 * before the slash (openai/gpt-oss-120b on Groq is OpenAI's), else the provider's own.
 */
export function modelMaker(provider: ProviderId, model: string): ProviderId {
  const maker = model.includes("/") ? model.split("/")[0] : "";
  const known: Record<string, ProviderId> = {
    anthropic: "anthropic",
    openai: "openai",
    google: "google",
    "x-ai": "xai",
    deepseek: "deepseek",
    mistralai: "mistral",
  };
  return known[maker] ?? provider;
}

/** How the dialog and the account menu name a model: its label, or the id itself. */
export function modelLabel(provider: ProviderId, model: string): string {
  return PROVIDERS[provider].models.find((m) => m.id === model)?.label ?? model;
}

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
