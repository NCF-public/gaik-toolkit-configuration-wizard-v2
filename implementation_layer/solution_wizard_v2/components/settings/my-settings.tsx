"use client";

import { useActionState, useState } from "react";
import { savePreferences, type SettingsState } from "@/app/settings-actions";
import { OwnKeyDialog, type OwnKeyLabels } from "@/components/own-key-dialog";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { fillTemplate } from "@/lib/chat-template";
import { keepTyped } from "@/lib/keep-typed";
import { amountInput, formatEur, usdToEur } from "@/lib/money";
import { modelName } from "@/lib/model-name";
import type { OwnKeySummary } from "@/lib/providers";
import type { TierStrings } from "@/lib/tier-strings";
import type { ApiProfile } from "@/lib/wizard-api-client";
import { Group, Row } from "./parts";
import { SaveState } from "./save-state";

/** The user's defaults for a new session and their own lower cap. */
export function MyPreferences({ profile, s, locale }: { profile: ApiProfile; s: TierStrings; locale: "fi" | "en" }) {
  const [state, save] = useActionState<SettingsState, FormData>(savePreferences, {});
  const [model, setModel] = useState(profile.preferences.model ?? "");
  const takesEffort = profile.models.find((m) => m.id === (model || profile.default_model))?.effort;
  const eur = (usd: number) => formatEur(usdToEur(usd, profile.usd_eur_rate), locale);
  const ownCap = amountInput(
    profile.caps.own_usd === null ? null : usdToEur(profile.caps.own_usd, profile.usd_eur_rate),
    locale,
  );
  return (
    <form action={save} {...keepTyped}>
      <Group title={s.mine.startChoice}>
        <Row label={s.model} htmlFor="pref-model">
          <select id="pref-model" name="model" value={model} onChange={(e) => setModel(e.target.value)} className="input-field">
            <option value="">{`${s.modelDefault} (${modelName(profile.default_model)})`}</option>
            {profile.models.map((m) => (
              <option key={m.id} value={m.id}>
                {modelName(m.id)}
              </option>
            ))}
          </select>
        </Row>
        {takesEffort && (
          <Row label={s.effort} htmlFor="pref-effort">
            <select id="pref-effort" name="effort" defaultValue={profile.preferences.effort ?? ""} className="input-field">
              <option value="">{s.effortDefault}</option>
              {profile.efforts.map((e) => (
                <option key={e} value={e}>
                  {s.efforts[e] ?? e}
                </option>
              ))}
            </select>
          </Row>
        )}
        <Row label={s.mine.ownCap.label} hint={s.mine.ownCap.hint} htmlFor="pref-cap">
          <input
            id="pref-cap"
            name="own_cap"
            inputMode="decimal"
            autoComplete="off"
            aria-describedby="pref-cap-hint"
            defaultValue={ownCap}
            className="input-field tabular-nums"
          />
          <input type="hidden" name="was:own_cap" value={ownCap} />
        </Row>
      </Group>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <PendingSubmitButton label={s.save} pendingLabel={s.saving} className="btn-brand" />
        <SaveState state={state} s={s} max={eur} />
      </div>
    </form>
  );
}

/** The own API key: whether one is in use, and the dialog that changes it. The
 *  key stays in this browser (lib/own-key.ts); the page gets only its end. */
export function MyKey({
  current,
  allowed,
  openCode,
  labels,
  s,
}: {
  current: OwnKeySummary | null;
  allowed: boolean;
  openCode: boolean;
  labels: OwnKeyLabels;
  s: TierStrings;
}) {
  const [asking, setAsking] = useState(false);
  const tail = current?.tail ?? null;
  const status = !tail ? s.mine.keyNone : fillTemplate(allowed ? s.mine.keyInUse : s.mine.keyNotUsed, { tail });
  return (
    <Row label={s.mine.key} hint={tail && allowed ? s.mine.keyUsage : undefined}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span data-testid="my-key" className="text-sm tabular-nums text-text-secondary">
          {status}
        </span>
        <button type="button" onClick={() => setAsking(true)} className="btn-inline">
          {tail ? s.mine.keyChange : s.mine.keyAdd}
        </button>
      </div>
      {asking && (
        <OwnKeyDialog current={current} openCode={openCode} labels={labels} onClose={() => setAsking(false)} />
      )}
    </Row>
  );
}
