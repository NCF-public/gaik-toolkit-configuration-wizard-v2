import { fillTemplate } from "./chat-template";
import type { ReviewWaiting } from "./poc-result-state";

/**
 * What the PoC tab knows about the generated package.
 *
 * wizard_api's `GET /sessions/{id}/poc/files` answers `generated` (files
 * exist) and, since the package check, `ready` plus `problems` (the files add
 * up to a package worth handing over). The tab used to read only `generated`,
 * so a package the API itself called not ready — an unwired run_poc.py, no gaik
 * in the requirements — was shown as "Generated PoC package" with a download
 * button and an enabled sandbox run.
 *
 * An answer without `ready` (the mock store, an older api) does not say the
 * package is bad, so it counts as ready: only an explicit `ready: false`
 * withholds the download and the run.
 */
export type PocPackageState = {
  generated: boolean;
  ready: boolean;
  problems: string[];
  files: string[];
  /**
   * The deployment package as its zip names its files: `poc/...`, and beside
   * it the blueprint, the diagrams, the documentation and the AI marker. From
   * an answer without `package_files` (the mock store, an older api): the
   * files under `poc/` and what `solution_files` names beside it.
   */
  packageFiles: string[];
  /**
   * What only the working version carries (the test input, a run's output):
   * each by its outermost folder the package has nothing of (`sample_input/`),
   * or by its own path inside a folder the package carries. Empty where the answer
   * does not list the deployment package.
   */
  workOnly: string[];
  /** The sandbox run wizard_api has recorded as successful, or null (#143, #253). */
  recordedRun: string | null;
  /** Digest of the files a preflight reads; a new one means the agent changed the package. */
  version: string | null;
  /** wizard_api's digest of the package as a test run is tied to it (`package_digest`); null from an api without it. */
  packageDigest: string | null;
  /** That digest as it was for the run recorded as successful (the session's `last_successful_run_package`). */
  testedPackage: string | null;
  /** The items that run left waiting for a person's decision; null where the answer does not say. */
  review: ReviewWaiting | null;
  /** Whether the package ships app.py + ui/solution.json so the opt-in Next.js starter can be bundled. */
  supportsFrontend: boolean;
};

export const NO_POC_PACKAGE: PocPackageState = {
  generated: false,
  ready: false,
  problems: [],
  files: [],
  packageFiles: [],
  workOnly: [],
  recordedRun: null,
  version: null,
  packageDigest: null,
  testedPackage: null,
  review: null,
  supportsFrontend: false,
};

export function pocPackageState(raw: unknown): PocPackageState {
  if (typeof raw !== "object" || raw === null) return NO_POC_PACKAGE;
  const d = raw as {
    generated?: unknown;
    ready?: unknown;
    problems?: unknown;
    files?: unknown;
    package_files?: unknown;
    solution_files?: unknown;
    supports_frontend?: unknown;
    recordedRun?: unknown;
    version?: unknown;
    package_digest?: unknown;
    testedPackage?: unknown;
    reviewWaiting?: unknown;
    reviewDecided?: unknown;
  };
  const text = (v: unknown): string | null => (typeof v === "string" && v ? v : null);
  const recordedRun = text(d.recordedRun);
  const version = text(d.version);
  const testedPackage = text(d.testedPackage);
  const review =
    typeof d.reviewWaiting === "number"
      ? { waiting: d.reviewWaiting, decided: typeof d.reviewDecided === "number" ? d.reviewDecided : 0 }
      : null;
  const generated = Boolean(d.generated);
  if (!generated) return { ...NO_POC_PACKAGE, recordedRun, testedPackage, review };
  const strings = (v: unknown): string[] =>
    Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : [];
  const files = strings(d.files);
  const listed = Array.isArray(d.package_files);
  const packageFiles = listed
    ? strings(d.package_files)
    : [...files.map((f) => `poc/${f}`), ...strings(d.solution_files)];
  const inPackage = new Set(packageFiles);
  // The folders the package carries something of, so a file left out of one
  // (src/__pycache__/a.pyc beside src/a.py) is named by itself, not by src/.
  const packageFolders = new Set(
    packageFiles.flatMap((f) => f.split("/").slice(0, -1).map((_, i, parts) => parts.slice(0, i + 1).join("/"))),
  );
  // A left-out file is named by its outermost folder the package has nothing of.
  const workOnlyName = (f: string) => {
    const parts = f.split("/");
    for (let i = 1; i < parts.length; i++) {
      const folder = parts.slice(0, i).join("/");
      if (!packageFolders.has(`poc/${folder}`)) return `${folder}/`;
    }
    return f;
  };
  const workOnly = listed
    ? [...new Set(files.filter((f) => !inPackage.has(`poc/${f}`)).map(workOnlyName))]
    : [];
  const supportsFrontend =
    typeof d.supports_frontend === "boolean"
      ? d.supports_frontend
      : inPackage.has("poc/app.py") && inPackage.has("poc/ui/solution.json");
  return {
    generated: true,
    ready: d.ready !== false,
    problems: strings(d.problems),
    files,
    packageFiles,
    workOnly,
    recordedRun,
    version,
    packageDigest: text(d.package_digest),
    testedPackage,
    review,
    supportsFrontend,
  };
}

/** The two answers describe the same package, so there is nothing to re-render. */
export function samePocPackage(a: PocPackageState, b: PocPackageState): boolean {
  return (
    a.generated === b.generated &&
    a.ready === b.ready &&
    a.recordedRun === b.recordedRun &&
    a.version === b.version &&
    a.packageDigest === b.packageDigest &&
    a.testedPackage === b.testedPackage &&
    a.review?.waiting === b.review?.waiting &&
    a.review?.decided === b.review?.decided &&
    a.supportsFrontend === b.supportsFrontend &&
    a.problems.length === b.problems.length &&
    a.problems.every((p, i) => p === b.problems[i]) &&
    a.files.length === b.files.length &&
    a.files.every((f, i) => f === b.files[i]) &&
    // The documentation is written after the test run: the list grows without the package changing.
    a.packageFiles.length === b.packageFiles.length &&
    a.packageFiles.every((f, i) => f === b.packageFiles[i])
  );
}

/**
 * A package problem as the tab says it (#144). wizard_api writes its problems
 * in English for the agent as much as for the user ("run_poc.py still has 6
 * TODO marker(s), first at line 326: the package is not finished"), and the
 * tab showed them as they were, also in the Finnish UI. The two that every
 * unfinished package has, a missing file and an entrypoint still marked TODO,
 * are said in the UI language; any other comes as the server wrote it.
 */
export function pocProblemText(
  problem: string,
  words: { missing: string; unfinished: string },
): string {
  const missing = /^(\S+) is missing$/.exec(problem);
  if (missing) return fillTemplate(words.missing, { file: missing[1] });
  const todo = /^(\S+) still has (\d+) TODO marker\(s\), first at line (\d+)\b/.exec(problem);
  if (todo) return fillTemplate(words.unfinished, { file: todo[1], n: todo[2], line: todo[3] });
  return problem;
}
