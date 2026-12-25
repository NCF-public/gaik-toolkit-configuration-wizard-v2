"use client";

import { useState } from "react";
import { fillTemplate } from "@/lib/chat-template";
import { languageNames, transcriptionNotes, type TranscriptionView } from "@/lib/transcription";
import type { TranscriptionStrings } from "@/lib/transcription-strings";

/** Which service transcribes the session's recordings, and what that means for them. */
export function TranscriptionChoice({
  sessionId,
  view,
  onChange,
  onSaving,
  disabled,
  t,
  locale,
}: {
  sessionId: string;
  view: TranscriptionView;
  onChange: (view: TranscriptionView) => void;
  /** While a choice is being stored a run could still start with the one before. */
  onSaving: (saving: boolean) => void;
  /** While a run goes: it keeps the service it started with. */
  disabled: boolean;
  t: TranscriptionStrings;
  locale: string;
}) {
  const [saving, setSaving] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  async function choose(service: string) {
    setSaving(service);
    onSaving(true);
    setFailed(false);
    try {
      const res = await fetch(`/api/sessions/${sessionId}/transcription`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ service }),
      });
      if (!res.ok) throw new Error(String(res.status));
      onChange((await res.json()) as TranscriptionView);
    } catch {
      setFailed(true);
    } finally {
      setSaving(null);
      onSaving(false);
    }
  }

  return (
    <fieldset data-testid="transcription-choice" className="min-w-0 border-t border-border px-4 py-3">
      <legend className="sr-only">{t.title}</legend>
      <p aria-hidden="true" className="text-sm font-medium text-text">
        {t.title}
      </p>
      <div className="mt-2 divide-y divide-border">
        {view.services.map((service) => {
          const other =
            view.language !== null && service.languages.length > 0 && !service.languages.includes(view.language);
          return (
            <label key={service.id} className="flex items-start gap-2.5 py-2 text-sm">
              <input
                type="radio"
                name="transcription-service"
                className="mt-0.5"
                checked={(saving ?? view.chosen) === service.id}
                disabled={disabled || saving !== null || service.reason !== null}
                onChange={() => void choose(service.id)}
              />
              <span className="min-w-0">
                <span className={`break-words ${service.reason ? "text-text-muted" : "text-text"}`}>
                  {service.name ?? t.cloud}
                </span>
                <span className="block text-xs text-text-secondary">
                  {t.where[service.processed]} ·{" "}
                  {service.languages.length
                    ? fillTemplate(t.suits, { languages: languageNames(service.languages, locale) })
                    : t.suitsAny}
                </span>
                {service.reason ? (
                  <span className="block text-xs text-text-secondary">{t.reasons[service.reason]}</span>
                ) : (
                  other && (
                    <span className="block text-xs text-warning-text">
                      {fillTemplate(t.notListed, { language: languageNames([view.language as string], locale) })}
                    </span>
                  )
                )}
              </span>
            </label>
          );
        })}
      </div>
      <div aria-live="polite" className="mt-1 space-y-1 text-xs leading-snug">
        {transcriptionNotes(view, t).map((note) => (
          <p key={note.text} className={note.tone === "warning" ? "text-warning-text" : "text-text-secondary"}>
            {note.text}
          </p>
        ))}
        {failed && <p className="text-danger-text">{t.failed}</p>}
      </div>
    </fieldset>
  );
}
