import type { FormEvent } from "react";

/**
 * For a form with a server action whose refusal leaves the form on the page.
 * React resets such a form after every action: what was typed is gone, and a
 * controlled select falls back to its first option while its state says
 * otherwise, so the next save would send a choice nobody made. A form that was
 * saved is drawn anew from what is stored (its key).
 */
export const keepTyped = {
  onReset: (event: FormEvent<HTMLFormElement>) => event.preventDefault(),
};
