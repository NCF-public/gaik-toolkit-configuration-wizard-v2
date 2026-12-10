"use client";

import { useActionState, useEffect, useRef, useState } from "react";
import { removeOwnKey, saveOwnKey, type OwnKeyState } from "@/app/own-key-actions";
import { AnthropicMark, Icon } from "@/components/icons";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import type { Dict } from "@/lib/i18n";

export type OwnKeyLabels = Dict["ownKey"];

/** Where an Anthropic API key is created. */
const CONSOLE_KEYS_URL = "https://platform.claude.com/settings/keys";
const INITIAL: OwnKeyState = { error: null };

/**
 * Sets, changes or removes the user's own Anthropic API key. The sidebar renders
 * it when the account menu asks, and it opens as it mounts: a dialog inside the
 * menu would close with it. The key goes to the server once, to be checked with
 * Anthropic and kept encrypted by wizard_api; the page never gets it back, only
 * its last four characters (`tail`).
 */
export function OwnKeyDialog({
  tail,
  canSave = true,
  labels,
  onClose,
}: {
  /** The last characters of the key in use; null when none is. */
  tail: string | null;
  /** False for a key left from before that the user's tier no longer uses: it can only be removed. */
  canSave?: boolean;
  labels: OwnKeyLabels;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  // Held here, so a refused key stays in the field to be corrected: a form
  // action empties an uncontrolled field.
  const [key, setKey] = useState("");
  const [saved, save] = useActionState(saveOwnKey, INITIAL);
  const [removed, remove] = useActionState(removeOwnKey, INITIAL);
  const error = saved.error ? labels.errors[saved.error] : null;

  useEffect(() => {
    const el = dialog.current;
    if (el && !el.open) el.showModal();
    // The field, not the first control: with a key in use that is Remove,
    // which an Enter right after opening would press.
    input.current?.focus();
  }, []);
  // Kept or removed: the account menu says so, and the question is answered.
  useEffect(() => {
    if (saved.saved || removed.saved) dialog.current?.close();
  }, [saved, removed]);

  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-labelledby="own-key-title"
      aria-describedby="own-key-body"
      data-testid="own-key-dialog"
      className="modal-dialog m-auto w-[min(28rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface p-5 text-text shadow-lg backdrop:bg-black/40"
    >
      <h2 id="own-key-title" className="flex items-center gap-2 text-base font-semibold text-text-strong">
        <AnthropicMark size={18} />
        {labels.title}
      </h2>
      <p id="own-key-body" className="mt-2 text-sm leading-relaxed text-text-secondary">
        {labels.body}
      </p>

      {tail && (
        <form
          action={remove}
          className="mt-4 flex items-center gap-3 rounded-md bg-surface-muted px-3 py-2"
        >
          <span data-testid="own-key-current" className="min-w-0 flex-1 text-sm text-text">
            {labels.current.replace("{tail}", `••••${tail}`)}
          </span>
          <PendingSubmitButton
            label={labels.remove}
            pendingLabel={labels.remove}
            className="shrink-0 rounded-md px-2 py-1 text-sm font-medium text-danger-text transition-[background-color,transform] duration-150 hover:bg-surface active:scale-[0.98] disabled:opacity-50"
          />
        </form>
      )}

      {canSave && (
      <form action={save} className="mt-4 space-y-3">
        <div>
          <label htmlFor="own-key-input" className="field-label">
            {tail ? labels.replaceLabel : labels.label}
          </label>
          <input
            ref={input}
            id="own-key-input"
            name="key"
            type="password"
            data-testid="own-key-input"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder="sk-ant-…"
            autoComplete="off"
            spellCheck={false}
            required
            aria-invalid={error ? true : undefined}
            aria-describedby={error ? "own-key-error" : undefined}
            className="input-field font-mono"
          />
          <a
            href={CONSOLE_KEYS_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-1.5 inline-flex items-center gap-1 text-[13px] text-brand-text underline-offset-2 hover:underline"
          >
            {labels.getKey}
            <Icon name="externalLink" size={12} />
          </a>
        </div>
        {error && (
          <p id="own-key-error" role="alert" className="text-sm text-danger-text">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" onClick={() => dialog.current?.close()} className="btn-secondary">
            {labels.cancel}
          </button>
          <PendingSubmitButton
            label={labels.save}
            pendingLabel={labels.checking}
            disabled={!key.trim()}
            className="btn-brand"
          />
        </div>
      </form>
      )}
      {removed.error && (
        <p role="alert" className="mt-3 text-sm text-danger-text">
          {labels.errors[removed.error]}
        </p>
      )}
      {!canSave && (
        <div className="mt-4 flex justify-end">
          <button type="button" onClick={() => dialog.current?.close()} className="btn-secondary">
            {labels.cancel}
          </button>
        </div>
      )}
    </dialog>
  );
}
