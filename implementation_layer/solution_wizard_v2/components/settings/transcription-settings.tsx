"use client";

import { useActionState, useState, useTransition } from "react";
import type { SettingsState } from "@/app/settings-actions";
import {
  removeTranscriptionServer,
  saveTranscriptionOptions,
  saveTranscriptionServer,
  testTranscriptionServer,
} from "@/app/transcription-actions";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { keepTyped } from "@/lib/keep-typed";
import type { TierStrings } from "@/lib/tier-strings";
import { languageNames } from "@/lib/transcription";
import type { TranscriptionStrings } from "@/lib/transcription-strings";
import type { ApiTranscriptionServer, ApiTranscriptionSettings } from "@/lib/wizard-api-client";
import { Group, Row } from "./parts";
import { SaveState } from "./save-state";

type Texts = { t: TranscriptionStrings; s: TierStrings };

/** The transcription services the organisation allows, for an admin. */
export function TranscriptionSettings({
  data,
  t,
  s,
  locale,
}: Texts & { data: ApiTranscriptionSettings; locale: string }) {
  // The refusals of this page beside the settings' own.
  const texts = { t, s: { ...s, errors: { ...s.errors, ...t.errors } } };
  const [editing, setEditing] = useState<string | null>(null);
  const canAdd = !data.locked && data.keys_can_be_stored;
  return (
    <div data-testid="transcription-settings">
      <p className="mb-6 text-sm text-text-secondary">{t.intro}</p>
      {data.locked && <p className="mb-4 text-sm text-warning-text">{t.locked}</p>}
      <Group title={t.services}>
        {data.servers.length === 0 && <p className="py-3 text-sm text-text-secondary">{t.none}</p>}
        {data.servers.map((server) =>
          editing === server.id ? (
            <ServerForm key={server.id} server={server} {...texts} close={() => setEditing(null)} />
          ) : (
            <ServerRow
              key={server.id}
              server={server}
              isDefault={data.default === server.id}
              locked={data.locked}
              edit={() => setEditing(server.id)}
              t={t}
              locale={locale}
            />
          ),
        )}
        {editing === "new" && <ServerForm {...texts} close={() => setEditing(null)} />}
      </Group>
      {editing !== "new" && (
        <div className="mt-3">
          <button type="button" className="btn-secondary" disabled={!canAdd} onClick={() => setEditing("new")}>
            {t.add}
          </button>
          {!data.keys_can_be_stored && <p className="mt-2 text-sm text-warning-text">{t.noDataKey}</p>}
        </div>
      )}
      <Options data={data} {...texts} />
    </div>
  );
}

function ServerRow({
  server,
  isDefault,
  locked,
  edit,
  t,
  locale,
}: {
  server: ApiTranscriptionServer;
  isDefault: boolean;
  locked: boolean;
  edit: () => void;
  t: TranscriptionStrings;
  locale: string;
}) {
  const [testing, start] = useTransition();
  const [result, setResult] = useState<string | null>(null);
  return (
    <div className="py-3" data-testid="transcription-server">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <div className="min-w-0">
          <p className="break-words text-sm font-medium text-text">
            {server.name}
            {isDefault && <span className="ml-2 text-xs font-normal text-text-muted">{t.isDefault}</span>}
          </p>
          <p className="mt-0.5 break-all text-xs text-text-muted">{server.address}</p>
          <p className="mt-0.5 text-xs text-text-secondary">
            {t.processedAs[server.processed]} ·{" "}
            {server.languages.length ? languageNames(server.languages, locale) : t.suitsAny}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="button"
            className="btn-secondary"
            aria-label={`${t.test}: ${server.name}`}
            disabled={testing}
            onClick={() => {
              setResult(null);
              start(async () => setResult(await testTranscriptionServer(server.id)));
            }}
          >
            {testing ? t.testing : t.test}
          </button>
          {!locked && (
            <>
              <button type="button" className="btn-inline" aria-label={`${t.edit}: ${server.name}`} onClick={edit}>
                {t.edit}
              </button>
              <form action={removeTranscriptionServer}>
                <input type="hidden" name="id" value={server.id} />
                <button type="submit" className="btn-inline" aria-label={`${t.remove}: ${server.name}`}>
                  {t.remove}
                </button>
              </form>
            </>
          )}
        </div>
      </div>
      <p
        role="status"
        data-testid="transcription-test"
        className={`text-sm ${result ? "mt-2" : ""} ${result === "ok" ? "text-success-text" : "text-danger-text"}`}
      >
        {result && (t.tests[result] ?? t.tests.failed)}
      </p>
    </div>
  );
}

function ServerForm({ server, t, s, close }: Texts & { server?: ApiTranscriptionServer; close: () => void }) {
  const [state, save] = useActionState<SettingsState, FormData>(async (before, form) => {
    const after = await saveTranscriptionServer(before, form);
    if (after.saved) close();
    return after;
  }, {});
  const id = server?.id ?? "new";
  const field = "input-field";
  return (
    <form action={save} {...keepTyped} data-testid="transcription-server-form" className="py-3">
      {!server && <p className="text-sm font-medium text-text">{t.addTitle}</p>}
      <input type="hidden" name="id" value={server?.id ?? ""} />
      <Row label={t.name} htmlFor={`${id}-name`}>
        <input id={`${id}-name`} name="name" required maxLength={60} defaultValue={server?.name} className={field} />
      </Row>
      <Row label={t.address} hint={t.addressHint} htmlFor={`${id}-address`}>
        <input
          id={`${id}-address`}
          name="address"
          required
          maxLength={300}
          defaultValue={server?.address}
          placeholder="https://"
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`${id}-address-hint`}
          className={field}
        />
      </Row>
      <Row label={t.key} hint={server ? t.keyKeep : undefined} htmlFor={`${id}-key`}>
        <input
          id={`${id}-key`}
          name="key"
          type="password"
          required={!server}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={server ? `${id}-key-hint` : undefined}
          className={`${field} font-mono`}
        />
      </Row>
      <Row label={t.languages} hint={t.languagesHint} htmlFor={`${id}-languages`}>
        <input
          id={`${id}-languages`}
          name="languages"
          defaultValue={server?.languages.join(", ")}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`${id}-languages-hint`}
          className={field}
        />
      </Row>
      <Row label={t.processed} htmlFor={`${id}-processed`}>
        <select id={`${id}-processed`} name="processed" defaultValue={server?.processed ?? "own"} className={field}>
          <option value="own">{t.processedAs.own}</option>
          <option value="external">{t.processedAs.external}</option>
        </select>
      </Row>
      <div className="mt-2 flex flex-wrap items-center gap-3">
        <PendingSubmitButton label={s.save} pendingLabel={s.saving} className="btn-brand" />
        <button type="button" className="btn-inline" onClick={close}>
          {s.users.cancel}
        </button>
        <SaveState state={state} s={s} />
      </div>
    </form>
  );
}

function Options({ data, t, s }: Texts & { data: ApiTranscriptionSettings }) {
  const [state, save] = useActionState<SettingsState, FormData>(saveTranscriptionOptions, {});
  const [cloud, setCloud] = useState(data.cloud);
  const [chosen, setChosen] = useState(data.default ?? "");
  const choices = [...data.servers.map((x) => [x.id, x.name]), ...(cloud ? [["cloud", t.cloud]] : [])];
  return (
    <form action={save} {...keepTyped} data-testid="transcription-options">
      <div className="mt-8">
        <Group title={t.cloud}>
          <Row label={t.cloudAllowed} hint={t.cloudHint} htmlFor="transcription-cloud">
            <input
              id="transcription-cloud"
              name="cloud"
              type="checkbox"
              value="1"
              checked={cloud}
              onChange={(e) => setCloud(e.target.checked)}
              disabled={data.locked}
              aria-describedby="transcription-cloud-hint"
              className="size-4"
            />
          </Row>
            <Row label={t.defaultService} htmlFor="transcription-default">
              <select
                id="transcription-default"
                name="default"
                value={choices.some(([id]) => id === chosen) ? chosen : ""}
                onChange={(e) => setChosen(e.target.value)}
                disabled={data.locked}
                className="input-field"
              >
                <option value="">{t.noDefault}</option>
                {choices.map(([id, name]) => (
                  <option key={id} value={id}>
                    {name}
                  </option>
                ))}
              </select>
            </Row>
        </Group>
      </div>
      <div className="mt-4 flex flex-wrap items-center gap-3">
        <PendingSubmitButton label={s.save} pendingLabel={s.saving} disabled={data.locked} className="btn-brand" />
        <SaveState state={state} s={s} />
      </div>
    </form>
  );
}
