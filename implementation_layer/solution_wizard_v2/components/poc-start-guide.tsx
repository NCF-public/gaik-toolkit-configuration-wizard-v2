"use client";

import { useEffect, useRef, useState } from "react";
import { Icon } from "@/components/icons";
import type { Dict } from "@/lib/i18n";

/** The package README's commands for its test page (poc/README.md, "Setup"). */
const PAGE_COMMANDS = "pip install -r requirements.txt\npython app.py";

/**
 * How to start the downloaded package on one's own computer. First the way
 * that needs no programming: a coding assistant opened on the unzipped
 * package, given the message the package README's "Start here" quotes, sets
 * the package up and asks for the keys it lacks. The commands are behind a
 * disclosure. A package without the test page has no app.py: its message runs
 * run_poc.py, and the way by hand is the README.
 */
export function PocStartGuide({ hasTestPage, t }: { hasTestPage: boolean; t: Dict }) {
  const message = hasTestPage ? t.pocAssistantMessagePage : t.pocAssistantMessageRun;
  // "copied" for a moment after a copy; "selected" when there was no clipboard.
  const [state, setState] = useState<"idle" | "copied" | "selected">("idle");
  const timer = useRef<number | null>(null);
  const text = useRef<HTMLParagraphElement>(null);
  useEffect(
    () => () => {
      if (timer.current !== null) window.clearTimeout(timer.current);
    },
    [],
  );

  async function copy() {
    try {
      await navigator.clipboard.writeText(message);
    } catch {
      // No clipboard (an insecure origin, a refused permission): the message
      // is selected instead, for Ctrl+C.
      const node = text.current;
      if (node) window.getSelection()?.selectAllChildren(node);
      if (timer.current !== null) window.clearTimeout(timer.current);
      setState("selected");
      return;
    }
    setState("copied");
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setState("idle"), 2000);
  }
  const copied = state === "copied";

  return (
    <div className="flex flex-col gap-2 text-xs text-text-muted" data-testid="poc-start-guide">
      <p>{t.pocAssistantLead}</p>
      <div className="rounded-md border border-border bg-surface-muted">
        <p
          ref={text}
          className="px-2.5 pt-2 text-[11px] leading-relaxed text-text"
          data-testid="poc-assistant-message"
        >
          {message}
        </p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-1.5 pb-1.5 pt-1">
          <button
            type="button"
            onClick={() => void copy()}
            className="inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 font-medium text-text-secondary transition-[background-color,color,transform] duration-150 ease-out hover:bg-surface hover:text-text active:scale-95"
            data-testid="poc-assistant-copy"
          >
            <Icon name={copied ? "check" : "copy"} size={14} className={copied ? "text-success-text" : undefined} />
            {copied ? t.pocAssistantCopied : t.pocAssistantCopy}
          </button>
          {/* Always there, so what it gains is read out: the copy, or the
              selection made when there was no clipboard; the label's return
              to "Copy" is not. */}
          <span role="status" className="text-text-secondary" data-testid="poc-assistant-status">
            {state === "selected" ? (
              <span data-testid="poc-assistant-selected">{t.pocAssistantSelected}</span>
            ) : copied ? (
              <span className="sr-only">{t.pocAssistantCopied}</span>
            ) : null}
          </span>
        </div>
      </div>
      {hasTestPage ? (
        <details className="group" data-testid="poc-test-page-hint">
          <summary className="flex w-fit cursor-pointer list-none items-center gap-1.5 py-0.5 font-medium text-text-secondary transition-colors hover:text-text [&::-webkit-details-marker]:hidden">
            <Icon
              name="chevronRight"
              size={13}
              className="transition-transform duration-150 ease-out group-open:rotate-90"
            />
            {t.pocStartYourself}
          </summary>
          <p className="mt-1.5">{t.pocTestPageHint}</p>
          <pre className="mt-1.5 overflow-x-auto rounded-md border border-border bg-surface-muted px-2.5 py-1.5 font-mono text-[11px] leading-relaxed text-text">
            <code>{PAGE_COMMANDS}</code>
          </pre>
        </details>
      ) : (
        <p data-testid="poc-run-local-readme">{t.pocRunLocalReadme}</p>
      )}
    </div>
  );
}
