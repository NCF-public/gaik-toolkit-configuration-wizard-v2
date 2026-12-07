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
  const [copied, setCopied] = useState(false);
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
      return;
    }
    setCopied(true);
    if (timer.current !== null) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setCopied(false), 2000);
  }

  return (
    <div className="flex flex-col gap-2 text-xs text-text-muted" data-testid="poc-start-guide">
      <p>{t.pocAssistantLead}</p>
      <div className="relative rounded-md border border-border bg-surface-muted">
        <p
          ref={text}
          className="py-2 pl-2.5 pr-10 text-[11px] leading-relaxed text-text"
          data-testid="poc-assistant-message"
        >
          {message}
        </p>
        <button
          type="button"
          onClick={() => void copy()}
          className="icon-btn absolute right-1 top-1"
          aria-label={t.pocAssistantCopy}
          title={t.pocAssistantCopy}
          data-testid="poc-assistant-copy"
        >
          <Icon name={copied ? "check" : "copy"} size={14} />
        </button>
        <span className="sr-only" aria-live="polite">
          {copied ? t.pocAssistantCopied : ""}
        </span>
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
