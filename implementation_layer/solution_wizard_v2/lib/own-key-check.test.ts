import { beforeEach, describe, expect, it, vi } from "vitest";

const mode = vi.hoisted(() => ({ dev: false, proxy: true, api: true }));
vi.mock("@/lib/supabase-auth", () => ({ devAuthActive: () => mode.dev }));
vi.mock("@/lib/proxy-auth", () => ({ proxyAuthEnabled: () => mode.proxy }));
vi.mock("@/lib/wizard-api-client", () => ({ wizardApiEnabled: () => mode.api }));

import { ANTHROPIC_MODELS_URL, checkOwnKey, keyCheckRequest } from "@/lib/own-key-check";
import { PROVIDER_IDS, type OwnAccount } from "@/lib/providers";

const KEY = "sk-ant-api03-own-key-for-the-test-000";
const ACCOUNT: OwnAccount = { provider: "anthropic", key: KEY, harness: "claude-code" };

beforeEach(() => {
  mode.dev = false;
  mode.proxy = true;
  mode.api = true;
});

const answering = (status: number) =>
  vi.fn<typeof fetch>().mockResolvedValue(new Response("{}", { status }));

describe("checkOwnKey", () => {
  it("asks Anthropic's model list with the key, and takes a key it accepts", async () => {
    const fetcher = answering(200);
    expect(await checkOwnKey(ACCOUNT, fetcher)).toBe("ok");
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit & { headers: Record<string, string> }];
    expect(url).toBe(ANTHROPIC_MODELS_URL);
    expect(url.startsWith("https://api.anthropic.com/")).toBe(true);
    expect(init.headers["x-api-key"]).toBe(KEY);
    // A redirect would carry the key to another host.
    expect(init.redirect).toBe("error");
  });

  it.each([400, 401, 403])("names a key Anthropic refuses (%i)", async (status) => {
    expect(await checkOwnKey(ACCOUNT, answering(status))).toBe("refused");
  });

  it.each([429, 500, 529])("does not take a key it could not check (%i)", async (status) => {
    expect(await checkOwnKey(ACCOUNT, answering(status))).toBe("unreachable");
  });

  it("does not take a key when Anthropic cannot be reached", async () => {
    const fetcher = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("fetch failed"));
    expect(await checkOwnKey(ACCOUNT, fetcher)).toBe("unreachable");
  });

  it("asks no one in the in-memory mock store, where no model is called", async () => {
    mode.dev = true;
    mode.proxy = false;
    mode.api = false;
    const fetcher = answering(401);
    expect(await checkOwnKey(ACCOUNT, fetcher)).toBe("ok");
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("asks Anthropic with the dev sign-in when wizard_api is set", async () => {
    mode.dev = true;
    mode.proxy = false;
    const fetcher = answering(401);
    expect(await checkOwnKey(ACCOUNT, fetcher)).toBe("refused");
  });

  it("asks Google with its own header, never in the address", async () => {
    const fetcher = answering(400);
    const key = "AIzaSy" + "A".repeat(33);
    expect(await checkOwnKey({ provider: "google", key, harness: "opencode" }, fetcher)).toBe("refused");
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit & { headers: Record<string, string> }];
    expect(url).not.toContain(key);
    expect(init.headers["x-goog-api-key"]).toBe(key);
  });
});

describe("keyCheckRequest", () => {
  const keys: Record<string, string> = {
    anthropic: KEY,
    openai: "sk-proj-" + "a".repeat(30),
    google: "AIza" + "b".repeat(35),
    azure: "c".repeat(32),
    openrouter: "sk-or-v1-" + "d".repeat(30),
    mistral: "e".repeat(32),
    groq: "gsk_" + "f".repeat(40),
    xai: "xai-" + "g".repeat(40),
    deepseek: "sk-" + "h".repeat(30),
    aitta: "eyJ" + "i".repeat(60) + "." + "j".repeat(1100) + "." + "k".repeat(500),
  };

  it.each(PROVIDER_IDS)("asks %s over https on its own host, with the key in a header only", (provider) => {
    const account: OwnAccount = {
      provider,
      key: keys[provider],
      harness: "opencode",
      ...(provider === "azure" ? { resource: "my-resource" } : {}),
    };
    const { url, headers } = keyCheckRequest(account);
    expect(url.startsWith("https://")).toBe(true);
    expect(url).not.toContain(account.key);
    expect(Object.values(headers).join(" ")).toContain(account.key);
  });

  it("asks an Azure deployment's own resource", () => {
    const { url } = keyCheckRequest({ provider: "azure", key: keys.azure, harness: "opencode", resource: "hh-ai" });
    expect(new URL(url).host).toBe("hh-ai.openai.azure.com");
  });
});
