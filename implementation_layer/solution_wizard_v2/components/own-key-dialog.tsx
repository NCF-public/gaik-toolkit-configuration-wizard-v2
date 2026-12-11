"use client";

import { useActionState, useEffect, useId, useRef, useState, type CSSProperties } from "react";
import { removeOwnKey, saveOwnKey, type OwnKeyState } from "@/app/own-key-actions";
import { HarnessMark, Icon, ProviderMark } from "@/components/icons";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import type { Dict } from "@/lib/i18n";
import {
  PROVIDER_IDS,
  PROVIDERS,
  defaultHarness,
  modelLabel,
  modelMaker,
  type Harness,
  type OwnKeySummary,
  type ProviderId,
} from "@/lib/providers";

export type OwnKeyLabels = Dict["ownKey"];

type ModelOption = (typeof PROVIDERS)[ProviderId]["models"][number];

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
  // again; its model still is, where its provider is.
  const usable = current && (openCode || current.harness !== "opencode") ? current : null;
  const [chosenProvider, setProvider] = useState<ProviderId>(usable?.provider ?? "anthropic");
  const [chosenHarness, setHarness] = useState<Harness>(usable?.harness ?? defaultHarness(chosenProvider));
  // Without OpenCode (an api that lost it while the dialog was open) only Claude
  // Code and Anthropic can be chosen, and the form says so instead of sending a
  // choice whose radio is disabled.
  const provider = openCode ? chosenProvider : "anthropic";
  const harness = openCode ? chosenHarness : "claude-code";
  // Held here, so a refused key stays in the field to be corrected: a form
  // action empties an uncontrolled field.
  const [key, setKey] = useState("");
  const [model, setModel] = useState(() => modelFor(provider, current));
  const [resource, setResource] = useState("");
  const [saved, save] = useActionState(saveOwnKey, INITIAL);
  const [removed, remove] = useActionState(removeOwnKey, INITIAL);
  // An answer about the provider that was sent is not shown under another one.
  const [answered, setAnswered] = useState<OwnKeyState | null>(null);
  const chosen = PROVIDERS[provider];
  const azure = provider === "azure";
  const problem = saved !== answered ? saved.error : null;
  const error = problem ? labels.errors[problem].replaceAll("{provider}", chosen.label) : null;
  // A saved model that has since left the list is still offered, not silently changed.
  const retired = current?.provider === provider && current.model ? current.model : null;
  const models: ModelOption[] =
    retired && !chosen.models.some((m) => m.id === retired)
      ? [...chosen.models, { id: retired, label: modelLabel(provider, retired) }]
      : chosen.models;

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
    setAnswered(saved);
    setProvider(next);
    // Claude Code runs Anthropic's models only.
    if (next !== "anthropic") setHarness("opencode");
    // A model is one provider's name for it; the next provider has its own.
    setModel(modelFor(next, current));
  };
  const chooseHarness = (next: Harness) => {
    setAnswered(saved);
    setHarness(next);
    if (next === "claude-code" && provider !== "anthropic") {
      setProvider("anthropic");
      setModel(modelFor("anthropic", current));
    }
  };
  const describedBy = (field: NonNullable<OwnKeyState["error"]>[]) =>
    problem && field.includes(problem) ? "own-key-error" : undefined;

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
        <fieldset aria-describedby={openCode ? undefined : "own-key-needs-opencode"}>
          <legend className="field-label">{labels.harness}</legend>
          {!openCode && (
            <span id="own-key-needs-opencode" className="sr-only">
              {labels.needsOpenCode}
            </span>
          )}
          {/* The chosen harness's background glides to the other one. */}
          <div
            className="relative grid w-full max-w-80 grid-cols-2 rounded-lg border border-border bg-surface-muted p-0.5"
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
                  className={`relative inline-flex items-center justify-center gap-2 rounded-md px-3 py-1.5 text-[13px] font-medium transition-[color,opacity,transform] duration-150 ${FOCUS_RING} ${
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
                  <HarnessMark
                    harness={id}
                    size={15}
                    className={`transition-opacity duration-150 ${harness === id ? "" : "opacity-60"}`}
                  />
                  {label}
                </label>
              );
            })}
          </div>
        </fieldset>

        <fieldset
          aria-describedby={openCode && harness === "claude-code" ? "own-key-on-opencode" : undefined}
        >
          <legend className="field-label">{labels.provider}</legend>
          {openCode && harness === "claude-code" && (
            <span id="own-key-on-opencode" className="sr-only">
              {labels.onOpenCode}
            </span>
          )}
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
                  className={`relative flex min-w-0 items-center gap-2 rounded-md border px-2.5 py-2 text-[13px] transition-[background-color,border-color,color,opacity,filter,transform] duration-200 ease-out motion-reduce:transition-none ${FOCUS_RING} ${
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
            aria-invalid={problem === "format" || problem === "refused" ? true : undefined}
            aria-describedby={describedBy(["format", "refused", "unreachable", "throttled", "unavailable", "harness"])}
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
                aria-invalid={problem === "resource" ? true : undefined}
                aria-describedby={describedBy(["resource"])}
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
                aria-invalid={problem === "model" ? true : undefined}
                aria-describedby={describedBy(["model"])}
                className="input-field font-mono"
              />
            </div>
          </div>
        ) : (
          <div key="model">
            <span id="own-key-model-label" className="field-label">
              {labels.model}
            </span>
            <input type="hidden" name="model" value={model} data-testid="own-key-model" />
            <ModelMenu
              provider={provider}
              models={models}
              value={model}
              onChange={setModel}
              name={labels.model}
              recommended={labels.recommended}
              invalid={problem === "model"}
              describedBy={describedBy(["model"])}
            />
          </div>
        )}

        {/* What runs on another provider was made and tested on Claude: said once, where it is chosen. */}
        {provider !== "anthropic" && (
          <p data-testid="own-key-other-models" className="reveal-in text-[13px] leading-relaxed text-text-muted">
            {labels.otherModels}
          </p>
        )}
        {provider === "aitta" && (
          <p data-testid="own-key-aitta-data" className="reveal-in text-[13px] leading-relaxed text-text-muted">
            {labels.aittaData}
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

/**
 * The provider's models as a menu under a field-sized button: each with its
 * maker's mark, the recommended one marked, the chosen one checked. It opens
 * upwards, over the fields above it, so that it stays inside the dialog.
 */
function ModelMenu({
  provider,
  models,
  value,
  onChange,
  name,
  recommended,
  invalid,
  describedBy,
}: {
  provider: ProviderId;
  models: ModelOption[];
  value: string;
  onChange: (model: string) => void;
  name: string;
  recommended: string;
  invalid: boolean;
  describedBy: string | undefined;
}) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const current = models.find((m) => m.id === value) ?? { id: value, label: modelLabel(provider, value) };
  const items = () => Array.from(box.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? []);

  // A press anywhere else puts the menu away.
  useEffect(() => {
    if (!open) return;
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Node && !box.current?.contains(e.target)) setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, [open]);
  // The menu opens with the cursor on what is chosen.
  useEffect(() => {
    if (!open) return;
    const all = items();
    (all.find((el) => el.getAttribute("aria-checked") === "true") ?? all[0])?.focus();
  }, [open]);

  return (
    <div ref={box} className="relative">
      <button
        ref={trigger}
        id="own-key-model"
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-labelledby="own-key-model-label own-key-model-value"
        aria-describedby={describedBy}
        data-invalid={invalid || undefined}
        data-testid="own-key-model-menu"
        onClick={() => setOpen((was) => !was)}
        onKeyDown={(e) => {
          if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
          e.preventDefault();
          setOpen(true);
        }}
        className="input-field flex cursor-pointer items-center gap-2.5 text-left transition-[border-color,box-shadow] duration-150"
      >
        <ProviderMark provider={modelMaker(provider, current.id)} size={16} />
        <span id="own-key-model-value" className="min-w-0 flex-1 truncate">
          {current.label}
        </span>
        {current.recommended && <RecommendedTag label={recommended} />}
        <Icon
          name="chevronDown"
          size={16}
          className={`shrink-0 text-text-muted transition-transform duration-150 ease-out motion-reduce:transition-none ${
            open ? "rotate-180" : ""
          }`}
        />
      </button>
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={name}
          style={{ "--pop-from": "4px" } as CSSProperties}
          className="pop-in absolute bottom-full left-0 z-40 mb-1.5 max-h-72 w-full overflow-y-auto rounded-xl border border-border bg-surface p-1 shadow-lg"
          data-testid="own-key-model-options"
          onKeyDown={(e) => {
            const all = items();
            const at = all.indexOf(document.activeElement as HTMLElement);
            if (e.key === "Escape") {
              // This Esc is the menu's: the dialog it stands in stays open.
              e.preventDefault();
              e.stopPropagation();
              setOpen(false);
              trigger.current?.focus();
            } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
              e.preventDefault();
              const step = e.key === "ArrowDown" ? 1 : -1;
              all[(Math.max(at, 0) + step + all.length) % all.length]?.focus();
            } else if (e.key === "Home" || e.key === "End") {
              e.preventDefault();
              all[e.key === "Home" ? 0 : all.length - 1]?.focus();
            } else if (e.key === "Tab") {
              setOpen(false);
            }
          }}
        >
          {models.map((m) => {
            const on = m.id === value;
            return (
              <button
                key={m.id}
                type="button"
                role="menuitemradio"
                aria-checked={on}
                onClick={() => {
                  onChange(m.id);
                  setOpen(false);
                  trigger.current?.focus();
                }}
                className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm transition-colors hover:bg-surface-muted focus:bg-surface-muted focus:outline-none"
              >
                <ProviderMark provider={modelMaker(provider, m.id)} size={16} />
                <span className={`min-w-0 flex-1 truncate ${on ? "font-medium text-brand-text" : "text-text"}`}>
                  {m.label}
                </span>
                {m.recommended && <RecommendedTag label={recommended} />}
                <Icon
                  name="check"
                  size={16}
                  className={`shrink-0 text-brand-text ${on ? "" : "invisible"}`}
                />
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

function RecommendedTag({ label }: { label: string }) {
  return (
    <span className="shrink-0 rounded-full bg-brand-soft px-2 py-0.5 text-[11px] font-medium text-brand-text">
      {label}
    </span>
  );
}

/** The model the dialog starts a provider on: the saved one there, else its default. */
function modelFor(provider: ProviderId, saved: OwnKeySummary | null): string {
  if (saved?.provider === provider && saved.model) return saved.model;
  // An Azure deployment is typed: empty means the default, shown as the placeholder.
  return provider === "azure" ? "" : PROVIDERS[provider].defaultModel;
}
