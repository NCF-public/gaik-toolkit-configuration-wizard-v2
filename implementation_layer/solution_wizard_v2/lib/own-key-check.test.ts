import { beforeEach, describe, expect, it, vi } from "vitest";

const mode = vi.hoisted(() => ({ dev: false, proxy: true, api: true }));
vi.mock("@/lib/supabase-auth", () => ({ devAuthActive: () => mode.dev }));
vi.mock("@/lib/proxy-auth", () => ({ proxyAuthEnabled: () => mode.proxy }));
vi.mock("@/lib/wizard-api-client", () => ({ wizardApiEnabled: () => mode.api }));

import { ANTHROPIC_MODELS_URL, checkOwnKey } from "@/lib/own-key-check";

const KEY = "sk-ant-api03-own-key-for-the-test-000";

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
    expect(await checkOwnKey(KEY, fetcher)).toBe("ok");
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit & { headers: Record<string, string> }];
    expect(url).toBe(ANTHROPIC_MODELS_URL);
    expect(url.startsWith("https://api.anthropic.com/")).toBe(true);
    expect(init.headers["x-api-key"]).toBe(KEY);
    // A redirect would carry the key to another host.
    expect(init.redirect).toBe("error");
  });

  it.each([401, 403])("names a key Anthropic refuses (%i)", async (status) => {
    expect(await checkOwnKey(KEY, answering(status))).toBe("refused");
  });

  it.each([429, 500, 529])("does not take a key it could not check (%i)", async (status) => {
    expect(await checkOwnKey(KEY, answering(status))).toBe("unreachable");
  });

  it("does not take a key when Anthropic cannot be reached", async () => {
    const fetcher = vi.fn<typeof fetch>().mockRejectedValue(new TypeError("fetch failed"));
    expect(await checkOwnKey(KEY, fetcher)).toBe("unreachable");
  });

  it("asks no one in the in-memory mock store, where no model is called", async () => {
    mode.dev = true;
    mode.proxy = false;
    mode.api = false;
    const fetcher = answering(401);
    expect(await checkOwnKey(KEY, fetcher)).toBe("ok");
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("asks Anthropic with the dev sign-in when wizard_api is set", async () => {
    mode.dev = true;
    mode.proxy = false;
    const fetcher = answering(401);
    expect(await checkOwnKey(KEY, fetcher)).toBe("refused");
  });
});
