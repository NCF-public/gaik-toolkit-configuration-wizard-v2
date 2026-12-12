import { expect, it } from "vitest";
import { modelName } from "@/lib/model-name";

it.each([
  ["claude-opus-5-5", "Claude Opus 5.5"],
  ["claude-sonnet-4-6", "Claude Sonnet 4.6"],
  ["claude-fable-5", "Claude Fable 5"],
  ["claude-haiku-4-5-20251001", "Claude Haiku 4.5"],
  ["us.anthropic.claude-haiku-4-5-20251001-v1:0", "Claude Haiku 4.5"],
  ["our-deployment", "our-deployment"],
])("%s reads as %s", (id, name) => expect(modelName(id)).toBe(name));
