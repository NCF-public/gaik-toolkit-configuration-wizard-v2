import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { PROVIDER_IDS, PROVIDERS, accountHeaders, accountProblem, modelLabel, type OwnAccount } from "@/lib/providers";

// wizard_api has the same table (wizard_api/own_key.py, PROVIDERS): a key this app
// keeps must be one the api takes, on the model the page says.
const ownKeyPy = readFileSync(join(__dirname, "..", "..", "wizard_api", "wizard_api", "own_key.py"), "utf8");
const anthropicFormat = ownKeyPy.match(/^OWN_KEY_FORMAT = re\.compile\(r"([^"]+)"\)/m)?.[1];
const pyEntries = new Map(
  [...ownKeyPy.matchAll(/"(\w+)": Provider\(\s*"([^"]+)",\s*(?:re\.compile\(r"([^"]+)"\)|OWN_KEY_FORMAT),\s*"([^"]+)"/g)].map(
    (m) => [m[1], { label: m[2], keyFormat: m[3] ?? anthropicFormat, defaultModel: m[4] }],
  ),
);

describe("the providers", () => {
  it("are the ones wizard_api takes", () => {
    expect([...pyEntries.keys()].sort()).toEqual([...PROVIDER_IDS].sort());
  });

  it.each(PROVIDER_IDS)("%s has wizard_api's label, key format and default model", (id) => {
    const py = pyEntries.get(id);
    expect(py).toBeDefined();
    expect(PROVIDERS[id].label).toBe(py?.label);
    expect(PROVIDERS[id].keyFormat.source).toBe(`^${py?.keyFormat}$`);
    expect(PROVIDERS[id].defaultModel).toBe(py?.defaultModel);
  });

  it.each(PROVIDER_IDS.filter((id) => id !== "azure"))(
    "%s offers its default model, each model once, under a name wizard_api takes",
    (id) => {
      const ids = PROVIDERS[id].models.map((m) => m.id);
      expect(ids).toContain(PROVIDERS[id].defaultModel);
      expect(new Set(ids).size).toBe(ids.length);
      for (const model of ids) {
        expect(accountProblem({ provider: id, key: "x", harness: "opencode", model }), model).not.toBe("model");
      }
    },
  );

  it("names an Azure OpenAI model by its deployment, which is typed", () => {
    expect(PROVIDERS.azure.models).toEqual([]);
    expect(modelLabel("azure", "my-gpt")).toBe("my-gpt");
    expect(modelLabel("anthropic", "claude-opus-5-6")).toBe("Claude Opus 5.6");
  });

  it("send a key that holds no quote or backslash, which OpenCode's configuration could not hold", () => {
    for (const id of PROVIDER_IDS) {
      expect(PROVIDERS[id].keyFormat.test(`${"a".repeat(40)}"`)).toBe(false);
      expect(PROVIDERS[id].keyFormat.test(`${"a".repeat(40)}\\`)).toBe(false);
    }
  });

  it("takes both kinds of Google key: AI Studio's and a Google Cloud key with a dot", () => {
    expect(PROVIDERS.google.keyFormat.test("AIza" + "b".repeat(35))).toBe(true);
    expect(PROVIDERS.google.keyFormat.test("AQ." + "Ab8RN6" + "c".repeat(44))).toBe(true);
    expect(PROVIDERS.google.keyFormat.test("AQ." + "c".repeat(40) + " ")).toBe(false);
  });
});

describe("an account", () => {
  const openai: OwnAccount = { provider: "openai", key: "sk-proj-" + "a".repeat(30), harness: "opencode" };

  it("goes to wizard_api in its own headers", () => {
    expect(accountHeaders({ ...openai, model: "gpt-6.1-terra" })).toEqual({
      "X-Wizard-Agent-Provider": "openai",
      "X-Wizard-Agent-Key": openai.key,
      "X-Wizard-Agent-Harness": "opencode",
      "X-Wizard-Agent-Model": "gpt-6.1-terra",
    });
  });

  it.each<[Partial<OwnAccount>, string | null]>([
    [{}, null],
    [{ key: "sk-ant-" + "a".repeat(30) + "\n" }, "format"],
    [{ model: "openai/gpt-oss-120b" }, null],
    [{ model: "../../etc" }, "model"],
    [{ model: "gpt 6" }, "model"],
    [{ harness: "claude-code" }, "harness"],
    [{ resource: "x" }, "resource"],
    [{ provider: "azure", key: "a".repeat(32) }, "resource"],
    [{ provider: "azure", key: "a".repeat(32), resource: "hh-ai" }, null],
    [{ provider: "azure", key: "a".repeat(32), resource: "hh.ai" }, "resource"],
  ])("with %j is %s", (change, problem) => {
    expect(accountProblem({ ...openai, ...change })).toBe(problem);
  });
});
