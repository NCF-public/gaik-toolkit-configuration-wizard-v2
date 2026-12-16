"use client";

import { useActionState, useEffect, useRef, useState } from "react";
import { changeUser, inviteUser, removeUser, type SettingsState } from "@/app/settings-actions";
import { PendingSubmitButton } from "@/components/pending-submit-button";
import { fillTemplate } from "@/lib/chat-template";
import { keepTyped } from "@/lib/keep-typed";
import { amountInput, formatEur, usdToEur } from "@/lib/money";
import type { TierStrings } from "@/lib/tier-strings";
import type { ApiUser, UsageTier } from "@/lib/wizard-api-client";
import { SaveState } from "./save-state";

const TIERS: UsageTier[] = ["advanced", "normal", "lite"];

export function InviteForm({ s }: { s: TierStrings }) {
  const [state, invite] = useActionState<SettingsState, FormData>(inviteUser, {});
  return (
    <section data-testid="invite-user">
      <h3 className="text-sm font-semibold text-text-strong">{s.users.inviteTitle}</h3>
      <form action={invite} {...keepTyped} key={state.saved ? state.at : "invite"} className="mt-2 flex flex-wrap items-end gap-2">
        <div className="min-w-0 flex-1 basis-56">
          <label htmlFor="invite-email" className="field-label">
            {s.users.email}
          </label>
          <input id="invite-email" name="email" type="email" required autoComplete="off" className="input-field" />
        </div>
        <div className="w-36">
          <label htmlFor="invite-tier" className="field-label">
            {s.users.tier}
          </label>
          <select id="invite-tier" name="tier" defaultValue="normal" className="input-field">
            {TIERS.map((tier) => (
              <option key={tier} value={tier}>
                {s.tiers[tier]}
              </option>
            ))}
          </select>
        </div>
        <PendingSubmitButton label={s.users.invite} pendingLabel={s.saving} className="btn-brand" />
      </form>
      <div className="mt-1.5 flex flex-wrap items-center gap-3">
        <p className="text-xs text-text-muted">{s.users.inviteNote}</p>
        <SaveState state={state} s={s} />
      </div>
    </section>
  );
}

/** One user: their marks and usage, and a form for what an admin gives them. */
export function UserRow({
  user,
  highestCap,
  capsLocked,
  rate,
  s,
  locale,
}: {
  user: ApiUser;
  /** The most an admin can give one user, in dollars. */
  highestCap: number | null;
  capsLocked: boolean;
  rate: number | null;
  s: TierStrings;
  locale: "fi" | "en";
}) {
  const [state, save] = useActionState<SettingsState, FormData>(changeUser, {});
  const [removing, setRemoving] = useState(false);
  const eur = (usd: number) => formatEur(usdToEur(usd, rate), locale);
  const was = amountInput(user.cap_usd === null ? null : usdToEur(user.cap_usd, rate), locale);
  const name = user.email ?? s.users.unknown;
  const id = `user-${user.owner_id}`;
  return (
    <li className="py-4" data-testid="user-row">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <p className="min-w-0 break-words text-sm font-medium text-text">
          {name}
          {user.admin && <span className="ml-2 text-xs font-normal text-text-muted">{s.admin}</span>}
          {!user.signed_in && <span className="ml-2 text-xs font-normal text-text-muted">{s.users.invited}</span>}
        </p>
        <p className="text-xs tabular-nums text-text-muted">
          {s.users.used} {eur(user.used_usd)}
          {user.cap_in_force_usd !== null && ` / ${eur(user.cap_in_force_usd)}`}
        </p>
      </div>
      <form action={save} {...keepTyped} className="mt-2 flex flex-wrap items-end gap-x-4 gap-y-2">
        <input type="hidden" name="owner" value={user.owner_id} />
        <input type="hidden" name="was:cap" value={was} />
        <input type="hidden" name="was:tier" value={user.tier} />
        {highestCap !== null && <input type="hidden" name="bound:cap" value={highestCap} />}
        <div className="w-32">
          <label htmlFor={`${id}-tier`} className="field-label">
            {s.users.tier}
          </label>
          <select id={`${id}-tier`} name="tier" defaultValue={user.tier} className="input-field">
            {TIERS.map((tier) => (
              <option key={tier} value={tier}>
                {s.tiers[tier]}
              </option>
            ))}
          </select>
        </div>
        <div className="w-32">
          <label htmlFor={`${id}-cap`} className="field-label">
            {s.users.cap}
          </label>
          <input
            id={`${id}-cap`}
            name="cap"
            defaultValue={was}
            disabled={capsLocked}
            inputMode="decimal"
            autoComplete="off"
            // What an empty field means.
            placeholder={user.tier_cap_usd === null ? s.org.noLimit : eur(user.tier_cap_usd)}
            className="input-field tabular-nums"
          />
        </div>
        <label className="inline-flex h-[2.375rem] items-center gap-2 text-sm text-text-secondary">
          <input type="checkbox" name="approver" value="1" defaultChecked={user.approver} className="h-4 w-4 accent-brand" />
          {s.approver}
        </label>
        <PendingSubmitButton label={s.save} pendingLabel={s.saving} className="btn-secondary" />
        <button type="button" onClick={() => setRemoving(true)} className="btn-inline mb-[3px]" data-tone="quiet">
          {s.users.remove}
        </button>
      </form>
      <SaveState state={state} s={s} max={eur} />
      {removing && <RemoveDialog user={user} name={name} s={s} onClose={() => setRemoving(false)} />}
    </li>
  );
}

function RemoveDialog({ user, name, s, onClose }: { user: ApiUser; name: string; s: TierStrings; onClose: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [state, remove] = useActionState<SettingsState, FormData>(removeUser, {});
  useEffect(() => {
    if (!dialog.current?.open) dialog.current?.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      onClose={onClose}
      aria-label={s.users.remove}
      className="modal-dialog m-auto w-[min(26rem,calc(100vw-2rem))] rounded-lg border border-border bg-surface p-5 text-text shadow-lg backdrop:bg-black/40"
    >
      <p className="break-words text-sm leading-relaxed">{fillTemplate(s.users.removeAsk, { email: name })}</p>
      <SaveState state={state} s={s} />
      <form action={remove} className="mt-4 flex justify-end gap-2">
        <input type="hidden" name="owner" value={user.owner_id} />
        <button type="button" onClick={() => dialog.current?.close()} className="btn-secondary">
          {s.users.cancel}
        </button>
        <PendingSubmitButton label={s.users.removeYes} pendingLabel={s.saving} className="btn-brand" />
      </form>
    </dialog>
  );
}
