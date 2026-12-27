"use client";

import Link from "next/link";
import { useActionState, useState, type ReactNode } from "react";
import {
  removeProviderKey,
  saveOrganisation,
  saveProviderKey,
  type SettingsState,
} from "@/app/settings-actions";
import { Icon } from "@/components/icons";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { fillTemplate } from "@/lib/chat-template";
import { amountInput, formatEur, usdToEur } from "@/lib/money";
import { keepTyped } from "@/lib/keep-typed";
import { weekdayName } from "@/lib/reset-date";
import { modelName } from "@/lib/model-name";
import type { TierStrings } from "@/lib/tier-strings";
import type { ApiSecurityState, ApiSetting, ApiSettings } from "@/lib/wizard-api-client";
import { Group, Row } from "./parts";
import { SaveState } from "./save-state";

type Unit = keyof TierStrings["org"]["units"];
const EUROS: Record<string, Unit> = {
  user_cap_usd: "eurUser",
  session_cap_usd: "eurSession",
  advanced_user_cap_usd: "eurUser",
  advanced_session_cap_usd: "eurSession",
};
const PLAIN: Record<string, Unit> = {
  deployment_cap_usd: "usdMonth",
  agent_budget_usd: "usd",
  cost_warn_ratio: "percent",
  chat_turns_per_minute: "minute",
  metered_calls_per_hour: "hour",
  sessions_per_user: "count",
  live_agents_per_user: "count",
  session_input_mb: "mb",
};

/**
 * The organisation's settings on one form. Each field also sends what it showed,
 * so only what the admin changed is stored (app/settings-actions.ts). A limit's
 * environment variable is its upper bound, and says so beside the field.
 */
export function OrganisationForm({
  data,
  approvers,
  rate,
  s,
  locale,
}: {
  data: ApiSettings;
  approvers: number;
  rate: number | null;
  s: TierStrings;
  locale: "fi" | "en";
}) {
  const [state, save] = useActionState<SettingsState, FormData>(saveOrganisation, {});
  const of = (name: string) => data.settings.find((x) => x.name === name) as ApiSetting;
  const str = (name: string) => String(of(name).value ?? "");
  const list = (name: string) => (of(name).value as string[]) ?? [];

  const [gate, setGate] = useState(str("gate_approval"));
  const [provider, setProvider] = useState(str("provider"));
  const [capReset, setCapReset] = useState(str("cap_reset"));
  const [allowed, setAllowed] = useState(list("allowed_models"));
  const [normal, setNormal] = useState(list("normal_models"));
  const [effort, setEffort] = useState(list("effort_models"));
  const [adding, setAdding] = useState("");

  const shown = (name: string, value: number) =>
    name in EUROS
      ? formatEur(usdToEur(value, rate), locale)
      : `${amountInput(name === "cost_warn_ratio" ? value * 100 : value, locale)} ${s.org.units[PLAIN[name]] ?? ""}`.trim();
  const hidden = (name: string, was: string) => <input type="hidden" name={`was:${name}`} value={was} />;
  const label = (name: string) => {
    const setting = of(name);
    return (
      <>
        {s.org.fields[name]?.label ?? name}
        {setting.locked && (
          <span className="ml-2 inline-flex items-center gap-1 text-xs text-text-muted">
            <Icon name="lock" size={12} />
            {s.org.locked}
          </span>
        )}
      </>
    );
  };

  const number = (name: string) => {
    const setting = of(name);
    const value = setting.value as number | null;
    const was = amountInput(
      value === null ? null : name in EUROS ? usdToEur(value, rate) : name === "cost_warn_ratio" ? value * 100 : value,
      locale,
    );
    const bound = setting.bound as number | null;
    return (
      <Row
        key={name}
        label={label(name)}
        hint={
          name === "cost_warn_ratio" || setting.locked
            ? undefined
            : bound === null
              ? s.org.noLimit
              : fillTemplate(s.org.atMost, { max: shown(name, bound) })
        }
        htmlFor={`set-${name}`}
      >
        <div className="flex items-center gap-2">
          <input
            id={`set-${name}`}
            name={name}
            defaultValue={was}
            inputMode="decimal"
            autoComplete="off"
            disabled={setting.locked}
            aria-describedby={`set-${name}-hint`}
            aria-invalid={state.field === name || undefined}
            className="input-field w-28 tabular-nums"
          />
          <span className="text-sm text-text-muted">{s.org.units[EUROS[name] ?? PLAIN[name]]}</span>
        </div>
        {hidden(name, was)}
        {bound !== null && <input type="hidden" name={`bound:${name}`} value={bound} />}
      </Row>
    );
  };

  const select = (
    name: string,
    options: Array<[string, string]>,
    control?: { value: string; onChange: (v: string) => void },
  ) => (
    <Row key={name} label={label(name)} hint={s.org.fields[name]?.hint} htmlFor={`set-${name}`}>
      <select
        id={`set-${name}`}
        name={name}
        disabled={of(name).locked}
        className="input-field"
        {...(control
          ? { value: control.value, onChange: (e) => control.onChange(e.target.value) }
          : { defaultValue: str(name) })}
      >
        {options.map(([value, text]) => (
          <option key={value} value={value}>
            {text}
          </option>
        ))}
      </select>
      {hidden(name, str(name))}
    </Row>
  );

  const flag = (name: string) => {
    const setting = of(name);
    const value = setting.value ? "1" : "0";
    return (
      <Row key={name} label={label(name)} hint={s.org.fields[name]?.hint} htmlFor={`set-${name}`}>
        {/* Off in the deployment: the admin cannot switch it on. */}
        <select id={`set-${name}`} name={name} defaultValue={value} disabled={setting.locked || setting.bound === false} className="input-field">
          <option value="1">{s.org.on}</option>
          <option value="0">{s.org.off}</option>
        </select>
        {hidden(name, value)}
      </Row>
    );
  };

  const modelOptions = allowed.map((m): [string, string] => [m, modelName(m)]);
  const toggle = (models: string[], set: (m: string[]) => void, model: string) =>
    set(models.includes(model) ? models.filter((m) => m !== model) : [...models, model]);
  const addModel = () => {
    const name = adding.trim();
    if (name && !allowed.includes(name)) setAllowed([...allowed, name]);
    setAdding("");
  };
  const check = (model: string, models: string[], set: (m: string[]) => void, name: string, text: string): ReactNode => (
    <label className="inline-flex min-h-8 items-center gap-2 text-sm text-text-secondary pointer-coarse:min-h-11">
      <input
        type="checkbox"
        checked={models.includes(model)}
        disabled={of(name).locked}
        onChange={() => toggle(models, set, model)}
        className="h-4 w-4 accent-brand"
      />
      {text}
    </label>
  );
  const listField = (name: string, models: string[]) => (
    <>
      <input type="hidden" name={name} value={models.filter((m) => allowed.includes(m)).join("\n")} />
      {hidden(name, list(name).join("\n"))}
    </>
  );

  return (
    <>
      <form action={save} {...keepTyped} data-testid="organisation-form">
        <p className="mb-6 text-sm text-text-secondary">{s.org.intro}</p>
        <Group title={s.org.groups.gate}>
          {select(
            "gate_approval",
            (["self", "second", "poc"] as const).map((m) => [m, s.org.gateModes[m]]),
            { value: gate, onChange: setGate },
          )}
          {gate !== "self" && approvers < 2 && (
            <p role="status" data-testid="few-approvers" className="flex items-start gap-2 py-3 text-sm text-warning-text">
              <Icon name="circleAlert" size={16} className="mt-0.5" />
              <span>
                {s.org.fewApprovers[approvers === 0 ? "0" : "1"]}{" "}
                <Link href="/settings/users" className="font-medium underline underline-offset-2">
                  {s.org.markApprovers}
                </Link>
              </span>
            </p>
          )}
        </Group>

        <Group title={s.org.groups.models}>
          <div className="py-3">
            <p className="text-sm text-text">{s.org.modelList}</p>
            <ul className="mt-2 divide-y divide-border" data-testid="allowed-models">
              {allowed.map((model) => (
                <li key={model} className="flex flex-wrap items-center gap-x-5 gap-y-1 py-1.5">
                  <span className="min-w-0 flex-1 basis-full break-words sm:basis-40 text-sm text-text" title={model}>
                    {modelName(model)}
                  </span>
                  {check(model, normal, setNormal, "normal_models", s.org.forNormal)}
                  {check(model, effort, setEffort, "effort_models", s.org.hasEffort)}
                  <button
                    type="button"
                    onClick={() => setAllowed(allowed.filter((m) => m !== model))}
                    disabled={of("allowed_models").locked || allowed.length === 1}
                    aria-label={fillTemplate(s.org.modelRemove, { model: modelName(model) })}
                    title={fillTemplate(s.org.modelRemove, { model: modelName(model) })}
                    className="icon-btn"
                  >
                    <Icon name="x" size={15} />
                  </button>
                </li>
              ))}
            </ul>
            <div className="mt-2 flex gap-2">
              <input
                aria-label={s.org.modelAdd}
                placeholder={s.org.modelAdd}
                value={adding}
                onChange={(e) => setAdding(e.target.value)}
                // Enter adds the model; it does not send the form.
                onKeyDown={(e) => {
                  if (e.key !== "Enter") return;
                  e.preventDefault();
                  addModel();
                }}
                disabled={of("allowed_models").locked}
                autoComplete="off"
                spellCheck={false}
                className="input-field"
              />
              <button type="button" onClick={addModel} disabled={!adding.trim()} className="btn-secondary">
                {s.org.modelAddButton}
              </button>
            </div>
            {listField("allowed_models", allowed)}
            {listField("normal_models", normal)}
            {listField("effort_models", effort)}
          </div>
          {select("default_model", modelOptions)}
          {select("fallback_model", [
            ["", s.org.noFallback],
            ...modelOptions,
            // The deployment's own fallback need not be one that users choose.
            ...(str("fallback_model") && !allowed.includes(str("fallback_model"))
              ? [[str("fallback_model"), modelName(str("fallback_model"))] as [string, string]]
              : []),
          ])}
          {select("agent_effort", [
            ["", s.effortDefault],
            ...of("agent_effort").choices.filter(Boolean).map((e): [string, string] => [e, s.efforts[e] ?? e]),
          ])}
        </Group>

        <Group title={s.org.groups.tiers}>
          {["user_cap_usd", "session_cap_usd", "advanced_user_cap_usd", "advanced_session_cap_usd"].map(number)}
          {select(
            "cap_reset",
            (["monthly", "weekly", "quarterly", "never"] as const).map((r) => [r, s.org.capResets[r]]),
            { value: capReset, onChange: setCapReset },
          )}
          {capReset === "weekly" &&
            select("cap_reset_weekday", of("cap_reset_weekday").choices.map((d) => [d, weekdayName(Number(d), locale)]))}
          {(capReset === "monthly" || capReset === "quarterly") &&
            select("cap_reset_day", of("cap_reset_day").choices.map((d) => [d, locale === "fi" ? `${d}.` : d]))}
        </Group>
        <Group title={s.org.groups.caps}>
          {["deployment_cap_usd", "agent_budget_usd", "cost_warn_ratio"].map(number)}
        </Group>
        <Group title={s.org.groups.rates}>
          {["chat_turns_per_minute", "metered_calls_per_hour", "sessions_per_user", "live_agents_per_user"].map(number)}
        </Group>
        <Group title={s.org.groups.security} testId="security-settings">
          {flag("own_keys")}
          {flag("web_search")}
          {flag("content_check")}
          {flag("personal_data_check")}
          {number("session_input_mb")}
          {data.security && <SecurityState state={data.security} s={s} />}
        </Group>

        <Group title={s.org.groups.provider}>
          {select(
            "provider",
            of("provider").choices.map((p) => [p, s.org.providers[p as keyof typeof s.org.providers] ?? p]),
            { value: provider, onChange: setProvider },
          )}
          {provider === "foundry" && (
            <Row label={label("provider_resource")} htmlFor="set-provider_resource">
              <input
                id="set-provider_resource"
                name="provider_resource"
                defaultValue={str("provider_resource")}
                disabled={of("provider_resource").locked}
                autoComplete="off"
                spellCheck={false}
                className="input-field"
              />
              {hidden("provider_resource", str("provider_resource"))}
            </Row>
          )}
        </Group>

        <div className="sticky bottom-0 -mx-1 mt-6 flex flex-wrap items-center gap-3 border-t border-border bg-surface px-1 py-3">
          <PendingSubmitButton label={s.save} pendingLabel={s.saving} className="btn-brand" />
          <SaveState state={state} s={s} max={(value, field) => shown(field ?? "", value)} />
        </div>
      </form>
      {provider !== "deployment" && !of("provider").locked && (
        <ProviderKey
          // Another provider has another key.
          key={provider}
          provider={provider}
          set={data.provider_key_for === provider} canStore={data.keys_can_be_stored} s={s} />
      )}
    </>
  );
}

/** The protections the installation sets: shown, never changed here. */
function SecurityState({ state, s }: { state: ApiSecurityState; s: TierStrings }) {
  const t = s.org.protections;
  const rows: Array<[string, string, string, boolean]> = [
    ["agent", t.agent, t.agentIn[state.agent], state.agent === "pod"],
    ["agent_network", t.network, t.networkTo[state.agent_network], state.agent_network === "listed"],
    ["malware_scan", t.malware, state.malware_scan ? s.org.on : s.org.off, state.malware_scan],
    ["data_encrypted", t.data, state.data_encrypted ? s.org.on : s.org.off, state.data_encrypted],
  ];
  return (
    <div className="py-3">
      <p className="text-sm text-text">{t.title}</p>
      <p className="mt-0.5 text-xs leading-snug text-text-muted">{t.hint}</p>
      <dl className="mt-2 divide-y divide-border">
        {rows.map(([id, name, value, ok]) => (
          <div key={id} data-testid={`protection-${id}`} data-ok={ok} className="flex flex-wrap items-start justify-between gap-x-6 gap-y-1 py-2 text-sm">
            <dt className="text-text-secondary">{name}</dt>
            <dd className={`flex items-start gap-2 sm:w-72 ${ok ? "text-text" : "text-warning-text"}`}>
              <Icon name={ok ? "check" : "circleAlert"} size={16} className="mt-0.5 shrink-0" />
              {value}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/** The provider's key, apart from the form above: it is write only. */
function ProviderKey({ provider, set, canStore, s }: { provider: string; set: boolean; canStore: boolean; s: TierStrings }) {
  const [state, save] = useActionState<SettingsState, FormData>(saveProviderKey, {});
  return (
    <section className="mt-6" data-testid="provider-key">
      <h3 className="text-sm font-semibold text-text-strong">{s.org.providerKey}</h3>
      <p className={`mt-1 text-sm ${set ? "text-text-secondary" : "text-warning-text"}`}>
        {!canStore ? s.org.noDataKey : set ? s.org.keyStored : s.org.keyMissing}
      </p>
      <form action={save} className="mt-3 flex flex-wrap items-center gap-2" key={state.saved ? state.at : "key"}>
        <input type="hidden" name="provider" value={provider} />
        <input
          name="key"
          type="password"
          aria-label={s.org.keyNew}
          placeholder={s.org.keyNew}
          autoComplete="off"
          spellCheck={false}
          required
          disabled={!canStore}
          className="input-field max-w-sm font-mono"
        />
        <PendingSubmitButton label={s.org.keySave} pendingLabel={s.saving} disabled={!canStore} className="btn-secondary" />
        {set && (
          <button type="submit" formAction={removeProviderKey} formNoValidate className="btn-inline">
            {s.org.keyRemove}
          </button>
        )}
        <SaveState state={state} s={s} />
      </form>
    </section>
  );
}
