"use client";

import type { Dict } from "@/lib/i18n";
import { diffLines, type DiffLine, type PocFileChange } from "@/lib/poc-changes";

const TONE: Record<DiffLine["kind"], string> = {
  added: "bg-success-bg text-success-text",
  removed: "bg-danger-bg text-danger-text",
  place: "text-text-muted",
  same: "text-text-secondary",
};

/** More files than this start closed, so that the list itself is read first. */
const OPEN_AT_MOST = 3;

/** The files that changed since the latest test run, each with its lines before and after. */
export function PackageChanges({ files, t }: { files: PocFileChange[]; t: Dict["pocChanges"] }) {
  return (
    <div className="border-t border-border px-4 py-3" data-testid="poc-changes">
      <h4 className="text-xs font-semibold text-text">
        {files.length === 1 ? t.titleOne : t.title.replace("{n}", String(files.length))}
      </h4>
      <ul className="mt-2 flex max-h-[28rem] flex-col gap-2 overflow-y-auto">
        {files.map((file) => (
          <li key={file.path} data-testid="poc-changed-file">
            <details open={files.length <= OPEN_AT_MOST} className="rounded-md border border-border">
              <summary className="cursor-pointer px-3 py-1.5 text-xs text-text">
                <span className="break-all font-mono">{file.path}</span>{" "}
                <span className="text-text-muted">
                  {t.status[file.status]}
                  {file.added !== null && file.removed !== null && ` · +${file.added} −${file.removed}`}
                </span>
              </summary>
              {file.diff === null ? (
                <p className="border-t border-border px-3 py-2 text-xs text-text-muted">{t.notShown}</p>
              ) : (
                <pre
                  className="m-0 max-h-72 overflow-auto border-t border-border py-1 text-xs leading-relaxed"
                  tabIndex={0}
                  aria-label={file.path}
                >
                  <code className="block w-max min-w-full">
                    {diffLines(file.diff).map((line, i) => (
                      <span key={i} className={`block px-3 ${TONE[line.kind]}`}>
                        {line.text || " "}
                      </span>
                    ))}
                  </code>
                </pre>
              )}
              {file.cut && <p className="border-t border-border px-3 py-2 text-xs text-warning-text">{t.cut}</p>}
            </details>
          </li>
        ))}
      </ul>
    </div>
  );
}
