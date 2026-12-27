/**
 * What changed in the PoC package since the latest test run was started, as
 * wizard_api's `GET /sessions/{id}/poc/changes` tells it. The PoC tab shows it
 * before the next run and does not start that run by itself (lib/poc-auto-run).
 */
export type PocFileChange = {
  path: string;
  status: "added" | "removed" | "changed";
  /** Lines added and removed; null where they cannot be shown. */
  added: number | null;
  removed: number | null;
  /** Unified diff without its file header; null for a file that is not text or is too large. */
  diff: string | null;
  /** The diff goes on past what is here. */
  cut: boolean;
};

export type PocChanges = {
  /** The package's version the answer is about; null when there is no earlier run to compare with. */
  version: string | null;
  /** Empty before the first run and for a package as it was last run. */
  files: PocFileChange[];
};

/** The answer, or null for one that cannot be trusted to name every change. */
export function pocChangesFrom(raw: unknown): PocChanges | null {
  if (typeof raw !== "object" || raw === null) return null;
  const { compared, version, files } = raw as { compared?: unknown; version?: unknown; files?: unknown };
  if (compared === false) return { version: null, files: [] };
  if (typeof version !== "string" || !Array.isArray(files)) return null;
  const read: PocFileChange[] = [];
  for (const file of files) {
    if (typeof file !== "object" || file === null) return null;
    const { path, status, added, removed, diff, cut } = file as Record<string, unknown>;
    if (typeof path !== "string" || (status !== "added" && status !== "removed" && status !== "changed")) return null;
    read.push({
      path,
      status,
      added: typeof added === "number" ? added : null,
      removed: typeof removed === "number" ? removed : null,
      diff: typeof diff === "string" ? diff : null,
      cut: cut === true,
    });
  }
  return { version, files: read };
}

export type DiffLine = { kind: "added" | "removed" | "place" | "same"; text: string };

export function diffLines(diff: string): DiffLine[] {
  if (!diff) return [];
  return diff.split("\n").map((text) => ({
    kind: text.startsWith("+") ? "added" : text.startsWith("-") ? "removed" : text.startsWith("@@") ? "place" : "same",
    text,
  }));
}
