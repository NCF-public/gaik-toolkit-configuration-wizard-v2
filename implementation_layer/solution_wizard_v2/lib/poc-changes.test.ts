import { describe, expect, it } from "vitest";
import { diffLines, pocChangesFrom } from "./poc-changes";

const file = { path: "run_poc.py", status: "changed", code: true, added: 1, removed: 1, diff: "@@ -1 +1 @@\n-a\n+b", cut: false };

describe("pocChangesFrom", () => {
  it("reads the api's answer", () => {
    const read = pocChangesFrom({ compared: true, version: "v2", files: [file] });
    expect(read).toEqual({
      version: "v2",
      files: [{ path: "run_poc.py", status: "changed", added: 1, removed: 1, diff: file.diff, cut: false }],
    });
  });

  it("holds for any version when there is no earlier run", () => {
    expect(pocChangesFrom({ compared: false, version: "v1", files: [] })).toEqual({ version: null, files: [] });
  });

  it("keeps a file whose lines cannot be shown", () => {
    const binary = { ...file, added: null, removed: null, diff: null };
    expect(pocChangesFrom({ version: "v2", files: [binary] })?.files[0]).toMatchObject({ diff: null, added: null });
  });

  it("takes nothing it cannot read for an answer without changes", () => {
    for (const raw of [null, "x", {}, { version: "v2" }, { files: [] }, { version: "v2", files: ["run_poc.py"] }, { version: "v2", files: [{ ...file, status: "moved" }] }]) {
      expect(pocChangesFrom(raw)).toBeNull();
    }
  });
});

describe("diffLines", () => {
  it("tells added, removed and unchanged lines apart", () => {
    expect(diffLines("@@ -1,2 +1,2 @@\n same\n-a\n+b").map((l) => l.kind)).toEqual(["place", "same", "removed", "added"]);
    expect(diffLines("")).toEqual([]);
  });
});
