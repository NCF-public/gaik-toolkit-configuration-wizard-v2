"use client";

import type { SettingsState } from "@/app/settings-actions";
import { fillTemplate } from "@/lib/chat-template";
import type { TierStrings } from "@/lib/tier-strings";

/** The answer to a save, beside its button: saved, or why not. */
export function SaveState({
  state,
  s,
  max,
}: {
  state: SettingsState;
  s: TierStrings;
  /** The bound in `state.max`, as the field shows amounts. */
  max?: (value: number, field: string | undefined) => string;
}) {
  if (state.error) {
    const text = s.errors[state.error] ?? s.failed;
    return (
      <p role="alert" data-testid="settings-error" className="text-sm text-danger-text">
        {fillTemplate(text, {
          max: state.max !== undefined ? (max?.(state.max, state.field) ?? String(state.max)) : "",
        })}
      </p>
    );
  }
  return (
    <p role="status" data-testid="settings-saved" className="text-sm text-success-text">
      {state.saved ? s.saved : ""}
    </p>
  );
}
