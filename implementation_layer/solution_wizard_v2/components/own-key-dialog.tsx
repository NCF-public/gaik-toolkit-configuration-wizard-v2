"use client";

import { useActionState, useEffect, useRef, useState } from "react";
import { removeOwnKey, saveOwnKey, type OwnKeyState } from "@/app/own-key-actions";
import { Icon, ProviderMark } from "@/components/icons";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import type { Dict } from "@/lib/i18n";
import {
  PROVIDER_IDS,
  PROVIDERS,
  defaultHarness,
  modelLabel,
  type Harness,
  type OwnKeySummary,
  type ProviderId,
} from "@/lib/providers";

export type OwnKeyLabels = Dict["ownKey"];

const INITIAL: OwnKeyState = { error: null };
const HARNESSES: { id: Harness; label: string }[] = [
  { id: "claude-code", label: "Claude Code" },
  { id: "opencode", label: "OpenCode" },
];
const FOCUS_RING = "has-[:focus-visible]:shadow-[0_0_0_3px_rgb(2_119_192/0.30)]";

/**
 * Sets, changes or removes the user's own model account: the harness that runs the
 * agent, a provider, its API key and a model. The sidebar renders it when the
 * account menu asks, and it opens as it mounts: a dialog inside the menu would close
 * with it. The key goes to the server once, to be checked with its provider and kept
 * in an HttpOnly cookie; the page never gets it back, only its last four characters.
 *
 * Claude Code runs Anthropic's models only; OpenCode runs every provider's, and only
 * an api that has it offers it (`openCode`). While Claude Code is chosen the other
 * providers stand dimmed, and choosing one chooses OpenCode. A model is chosen from
 * the provider's list, so that its name cannot be mistyped; an Azure OpenAI
 * deployment is named by its owner, so it is typed.
 */
export function OwnKeyDialog({
  current,
  openCode,
  labels,
  onClose,
}: {
  /** The account in use, without its key; null when none is. */
  current: OwnKeySummary | null;
  openCode: boolean;
  labels: OwnKeyLabels;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  // A saved account this wizard cannot run now (it has no OpenCode) is not chosen
  // again: its choice stands disabled, and a disabled choice is not sent.
  const usable = current && (openCode || current.harness !== "opencode") ? current : null;
  const [provider, setProvider] = useState<ProviderId>(usable?.provider ?? "anthropic");
  const [harness, setHarness] = useState<Harness>(usable?.harness ?? defaultHarness(provider));
  // Held here, so a refused key stays in the field to be corrected: a form
  // action empties an uncontrolled field.
  const [key, setKey] = useState("");
  const [model, setModel] = useState(() => modelFor(provider, usable));
  const [resource, setResource] = useState("");
  const [saved, save] = useActionState(saveOwnKey, INITIAL);
  const [removed, remove] = useActionState(removeOwnKey, INITIAL);
  const chosen = PROVIDERS[provider];
  const azure = provider === "azure";
  const error = saved.error ? labels.errors[saved.error].replaceAll("{provider}", chosen.label) : null;
  // A model saved before it left the list is still offered, not silently changed.
  const models =
    azure || chosen.models.some((m) => m.id === model)
      ? chosen.models
      : [...chosen.models, { id: model, label: modelLabel(provider, model) }];

  useEffect(() => {
    const el = dialog.current;
    if (el && !el.open) el.showModal();
    // The key field, not the first control: with a key in use that is Remove,
    // which an Enter right after opening would press.
    input.current?.focus();
  }, []);
  // Kept or removed: the account menu says so, and the question is answered.
  useEffect(() => {
    if (saved.saved || removed.saved) dialog.current?.close();
  }, [saved, removed]);

  const choose = (next: ProviderId) => {
    setProvider(next);
    // Claude Code runs Anthropic's models only.
    if (next !== "anthropic") setHarness("opencode");
    // A model is one provider's name for it; the next provider has its own.
    setModel(modelFor(next, current));
  };
  const chooseHarness = (next: Harness) => {
    setHarness(next);
    if (next === "claude-code" && provider !== "anthropic") {
      setProvider("anthropic");
      setModel(modelFor("anthropic", current));
    }
  };

  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-labelledby="own-key-title"
      aria-describedby="own-key-body"
      data-testid="own-key-dialog"
      className="modal-dialog m-auto w-[min(32rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface p-5 text-text shadow-lg backdrop:bg-black/40"
    >
      <h2 id="own-key-title" className="flex items-center gap-2 text-base font-semibold text-text-strong">
        <Icon name="keyRound" size={18} />
        {labels.title}
      </h2>
      <p id="own-key-body" className="mt-2 text-sm leading-relaxed text-text-secondary">
        {labels.body}
      </p>

      {current && (
        <form
          action={remove}
          className="mt-4 flex items-center gap-3 rounded-md bg-surface-muted px-3 py-2"
        >
          <ProviderMark provider={current.provider} size={16} className="text-text-strong" />
          <span data-testid="own-key-current" className="min-w-0 flex-1 truncate text-sm text-text">
            {labels.current
              .replace("{provider}", PROVIDERS[current.provider].label)
              .replace("{tail}", `••••${current.tail}`)}
          </span>
          <PendingSubmitButton
            label={labels.remove}
            pendingLabel={labels.remove}
            className="shrink-0 rounded-md px-2 py-1 text-sm font-medium text-danger-text transition-[background-color,transform] duration-150 hover:bg-surface active:scale-[0.98] disabled:opacity-50"
          />
        </form>
      )}

      <form action={save} className="mt-4 space-y-4">
        <fieldset>
          <legend className="field-label">{labels.harness}</legend>
          {/* The chosen harness's background glides to the other one. */}
          <div
            className="relative grid w-full max-w-72 grid-cols-2 rounded-lg border border-border bg-surface-muted p-0.5"
            data-testid="own-key-harness"
          >
            <span
              aria-hidden
              className={`absolute inset-y-0.5 left-0.5 w-[calc(50%-2px)] rounded-md bg-surface shadow-xs transition-transform duration-200 ease-[cubic-bezier(0.16,1,0.3,1)] motion-reduce:transition-none ${
                harness === "opencode" ? "translate-x-full" : "translate-x-0"
              }`}
            />
            {HARNESSES.map(({ id, label }) => {
              const off = id === "opencode" && !openCode;
              return (
                <label
                  key={id}
                  title={off ? labels.needsOpenCode : undefined}
                  className={`relative inline-flex items-center justify-center rounded-md px-3 py-1.5 text-[13px] font-medium transition-[color,transform] duration-150 ${FOCUS_RING} ${
                    off
                      ? "cursor-not-allowed text-text-muted opacity-60"
                      : harness === id
                        ? "cursor-pointer text-text-strong"
                        : "cursor-pointer text-text-muted hover:text-text active:scale-[0.98]"
                  }`}
                >
                  <input
                    type="radio"
                    name="harness"
                    value={id}
                    className="sr-only"
                    checked={harness === id}
                    disabled={off}
                    onChange={() => chooseHarness(id)}
                    data-testid={`own-key-harness-${id}`}
                  />
                  {label}
                </label>
              );
            })}
          </div>
        </fieldset>

        <fieldset>
          <legend className="field-label">{labels.provider}</legend>
          <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3" data-testid="own-key-providers">
            {PROVIDER_IDS.map((id) => {
              const off = id !== "anthropic" && !openCode;
              // Runs on OpenCode only: dimmed while Claude Code is chosen.
              const elsewhere = !off && id !== "anthropic" && harness === "claude-code";
              return (
                <label
                  key={id}
                  title={off ? labels.needsOpenCode : elsewhere ? labels.onOpenCode : undefined}
                  data-dimmed={elsewhere || undefined}
                  className={`flex min-w-0 items-center gap-2 rounded-md border px-2.5 py-2 text-[13px] transition-[background-color,border-color,color,opacity,filter,transform] duration-200 ease-out motion-reduce:transition-none ${FOCUS_RING} ${
                    provider === id
                      ? "border-brand bg-brand-soft font-medium text-text-strong"
                      : off
                        ? "cursor-not-allowed border-border text-text-muted opacity-50 grayscale"
                        : elsewhere
                          ? "cursor-pointer border-border text-text-muted opacity-45 grayscale hover:opacity-80 hover:grayscale-0 active:scale-[0.98]"
                          : "cursor-pointer border-border text-text hover:border-border-strong active:scale-[0.98]"
                  }`}
                >
                  <input
                    type="radio"
                    name="provider"
                    value={id}
                    className="sr-only"
                    checked={provider === id}
                    disabled={off}
                    onChange={() => choose(id)}
                    data-testid={`own-key-provider-${id}`}
                  />
                  <ProviderMark provider={id} size={16} />
                  <span className="truncate">{PROVIDERS[id].label}</span>
                </label>
              );
            })}
          </div>
        </fieldset>

        <div>
          <label htmlFor="own-key-input" className="field-label">
            {current ? labels.replaceLabel : labels.label}
          </label>
          <input
            ref={input}
            id="own-key-input"
            name="key"
            type="password"
            data-testid="own-key-input"
            value={key}
            onChange={(e) => setKey(e.target.value)}
            placeholder={chosen.placeholder}
            autoComplete="off"
            spellCheck={false}
            required
            aria-invalid={saved.error === "format" || saved.error === "refused" ? true : undefined}
            aria-describedby={error ? "own-key-error" : undefined}
            className="input-field font-mono"
          />
          <a
            href={chosen.keysUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="mt-1.5 inline-flex items-center gap-1 text-[13px] text-brand-text underline-offset-2 hover:underline"
          >
            {labels.getKey.replace("{provider}", chosen.label)}
            <Icon name="externalLink" size={12} />
          </a>
        </div>

        {azure ? (
          <div key="azure" className="reveal-in grid gap-3 sm:grid-cols-2">
            <div>
              <label htmlFor="own-key-resource" className="field-label">
                {labels.resource}
              </label>
              <input
                id="own-key-resource"
                name="resource"
                data-testid="own-key-resource"
                value={resource}
                onChange={(e) => setResource(e.target.value)}
                placeholder={labels.resourcePlaceholder}
                autoComplete="off"
                spellCheck={false}
                required
                aria-invalid={saved.error === "resource" ? true : undefined}
                className="input-field font-mono"
              />
            </div>
            <div>
              <label htmlFor="own-key-model" className="field-label">
                {labels.deployment}
              </label>
              <input
                id="own-key-model"
                name="model"
                data-testid="own-key-model"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                placeholder={chosen.defaultModel}
                autoComplete="off"
                spellCheck={false}
                aria-invalid={saved.error === "model" ? true : undefined}
                className="input-field font-mono"
              />
            </div>
          </div>
        ) : (
          <div key="model">
            <label htmlFor="own-key-model" className="field-label">
              {labels.model}
            </label>
            <div className="relative">
              <select
                id="own-key-model"
                name="model"
                data-testid="own-key-model"
                value={model}
                onChange={(e) => setModel(e.target.value)}
                aria-invalid={saved.error === "model" ? true : undefined}
                className="input-field cursor-pointer appearance-none pr-9"
              >
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
              <Icon
                name="chevronDown"
                size={16}
                className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-text-muted"
              />
            </div>
          </div>
        )}

        {/* What runs on another provider was made and tested on Claude: said once, where it is chosen. */}
        {provider !== "anthropic" && (
          <p data-testid="own-key-other-models" className="reveal-in text-[13px] leading-relaxed text-text-muted">
            {labels.otherModels}
          </p>
        )}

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
            disabled={!key.trim() || (azure && !resource.trim())}
            className="btn-brand"
          />
        </div>
      </form>
    </dialog>
  );
}

/** The model the dialog starts a provider on: the saved one there, else its default. */
function modelFor(provider: ProviderId, saved: OwnKeySummary | null): string {
  if (saved?.provider === provider && saved.model) return saved.model;
  // An Azure deployment is typed: empty means the default, shown as the placeholder.
  return provider === "azure" ? "" : PROVIDERS[provider].defaultModel;
}
