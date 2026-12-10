import type { ReactNode } from "react";

/** A titled group of settings: a heading and rows between lines, no card. */
export function Group({ title, children, testId }: { title: string; children: ReactNode; testId?: string }) {
  return (
    <section className="mt-8 first:mt-0" data-testid={testId}>
      <h3 className="text-sm font-semibold text-text-strong">{title}</h3>
      <div className="mt-2 divide-y divide-border border-y border-border">{children}</div>
    </section>
  );
}

/** One setting: what it is on the left, its control on the right (under it on a phone). */
export function Row({
  label,
  hint,
  htmlFor,
  children,
}: {
  label: ReactNode;
  hint?: ReactNode;
  /** The control's id; left out, the row only shows something. */
  htmlFor?: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between sm:gap-6">
      <div className="min-w-0 sm:max-w-[22rem]">
        {htmlFor ? (
          <label htmlFor={htmlFor} className="text-sm text-text">
            {label}
          </label>
        ) : (
          <span className="text-sm text-text">{label}</span>
        )}
        {hint && (
          <p id={htmlFor && `${htmlFor}-hint`} className="mt-0.5 text-xs leading-snug text-text-muted">
            {hint}
          </p>
        )}
      </div>
      <div className="min-w-0 sm:w-72 sm:shrink-0">{children}</div>
    </div>
  );
}

/** How much of a cap is used: an amount and, where there is a cap, a bar. */
export function Meter({
  used,
  cap,
  warnRatio,
  text,
  near,
  full,
  label,
}: {
  used: number;
  cap: number | null;
  warnRatio: number;
  text: string;
  near: string;
  full: string;
  label: string;
}) {
  const share = cap ? Math.min(1, used / cap) : 0;
  // wizard_api refuses a message with under 0.10 USD left, so the cap is full then.
  const state = cap === null ? "ok" : cap - used < 0.1 ? "full" : share >= warnRatio ? "near" : "ok";
  const tone = state === "full" ? "bg-danger-text" : state === "near" ? "bg-warning-text" : "bg-brand";
  return (
    <div data-testid="usage-meter" data-state={state}>
      <p className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm tabular-nums text-text">
        {text}
        {state !== "ok" && (
          <span className={`text-xs ${state === "full" ? "text-danger-text" : "text-warning-text"}`}>
            {state === "full" ? full : near}
          </span>
        )}
      </p>
      {cap !== null && (
        <div
          role="progressbar"
          aria-label={label}
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={Math.round(share * 100)}
          className="mt-1.5 h-1 overflow-hidden rounded-full bg-surface-muted"
        >
          <span className={`block h-full rounded-full ${tone}`} style={{ width: `${share * 100}%` }} />
        </div>
      )}
    </div>
  );
}
