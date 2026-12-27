"use server";

import { revalidatePath } from "next/cache";
import { eurToUsd, parseAmount } from "@/lib/money";
import { logger } from "@/lib/logger";
import { ownerId } from "@/lib/owner-id";
import { getAdminProfile, getProfile } from "@/lib/profile";
import {
  apiChangeSettings,
  apiChangeUser,
  apiInviteUser,
  apiRemoveProviderKey,
  apiRemoveUser,
  apiSavePreferences,
  apiSaveProviderKey,
  WizardApiError,
  type UsageTier,
} from "@/lib/wizard-api-client";

/**
 * What a settings form shows after a save. `error` is a code of
 * lib/tier-strings (`errors`), or "failed"; `max` the bound it names, in the
 * field's own unit; `field` the setting it is about. `at` tells two saves apart.
 */
export type SettingsState = {
  error?: string;
  max?: number;
  field?: string;
  saved?: boolean;
  at?: number;
};

const EMAIL = /^[^\s@,;:]+@[^\s@,;:]+\.[^\s@,;:]+$/;
const TIERS: readonly string[] = ["advanced", "normal", "lite"];

const done = (): SettingsState => {
  revalidatePath("/", "layout");
  return { saved: true, at: Date.now() };
};

/** wizard_api's refusal as the form says it; it has checked who may do this. */
function refused(err: unknown, what: string): SettingsState {
  if (err instanceof WizardApiError && err.code && err.status < 500) {
    let detail: Record<string, unknown> = {};
    try {
      detail = (JSON.parse(err.body) as { detail: Record<string, unknown> }).detail;
    } catch {
      // Only the code then.
    }
    const max = detail.bound ?? detail.cap_usd;
    return {
      error: err.code,
      at: Date.now(),
      ...(typeof max === "number" ? { max } : {}),
      ...(typeof detail.setting === "string" ? { field: detail.setting } : {}),
    };
  }
  logger.error({ err }, `${what} failed`);
  return { error: "failed", at: Date.now() };
}

const invalid = (error: string, field?: string): SettingsState => ({ error, field, at: Date.now() });

/** The user's own defaults and lower cap. */
export async function savePreferences(_: SettingsState, form: FormData): Promise<SettingsState> {
  const profile = await getProfile();
  if (!profile) return invalid("failed");
  const body: Parameters<typeof apiSavePreferences>[0] = {};
  if (form.has("model")) {
    body.model = String(form.get("model")) || null;
    // The level goes with its model: one that has none drops it.
    const takes = profile.models.find((m) => m.id === (body.model ?? profile.default_model))?.effort;
    body.effort = takes ? String(form.get("effort") ?? "") || null : null;
  }
  const typedCap = String(form.get("own_cap") ?? "").trim();
  if (form.has("own_cap") && typedCap !== String(form.get("was:own_cap") ?? "")) {
    const raw = typedCap;
    const eur = raw ? parseAmount(raw) : null;
    if (raw && eur === null) return invalid("number", "own_cap");
    body.own_cap_usd = eur === null ? null : eurToUsd(eur, profile.usd_eur_rate, profile.caps.given_usd);
  }
  try {
    await apiSavePreferences(body);
  } catch (err) {
    return refused(err, "preferences.save");
  }
  return done();
}

/** How a setting's field is typed: `eur` is shown in euros and stored in dollars. */
const NUMBERS: Record<string, "eur" | "usd" | "percent" | "count"> = {
  user_cap_usd: "eur",
  session_cap_usd: "eur",
  advanced_user_cap_usd: "eur",
  advanced_session_cap_usd: "eur",
  deployment_cap_usd: "usd",
  agent_budget_usd: "usd",
  cost_warn_ratio: "percent",
  chat_turns_per_minute: "count",
  metered_calls_per_hour: "count",
  sessions_per_user: "count",
  live_agents_per_user: "count",
  session_input_mb: "count",
};
const CHOICES = [
  "gate_approval",
  "provider",
  "provider_resource",
  "default_model",
  "fallback_model",
  "agent_effort",
  "cap_reset",
  "cap_reset_weekday",
  "cap_reset_day",
];
const FLAGS = ["own_keys", "web_search", "content_check", "personal_data_check"];
const MODEL_LISTS = ["allowed_models", "normal_models", "effort_models"];

/**
 * The organisation's settings. Only what the admin changed on the form is sent:
 * each field comes with what it showed (`was:<name>`), so a limit nobody touched
 * stays at its environment variable.
 */
export async function saveOrganisation(_: SettingsState, form: FormData): Promise<SettingsState> {
  const admin = await getAdminProfile();
  if (!admin) return invalid("failed");
  const values: Record<string, unknown> = {};
  const changed = (name: string) =>
    form.has(name) && String(form.get(name)) !== String(form.get(`was:${name}`) ?? "");

  for (const [name, kind] of Object.entries(NUMBERS)) {
    if (!changed(name)) continue;
    const raw = String(form.get(name)).trim();
    if (!raw) {
      values[name] = null;
      continue;
    }
    const value = parseAmount(raw);
    if (value === null) return invalid("number", name);
    const bound = Number(form.get(`bound:${name}`));
    values[name] =
      kind === "eur"
        ? eurToUsd(value, admin.usd_eur_rate, Number.isFinite(bound) && bound > 0 ? bound : null)
        : kind === "percent"
          ? value / 100
          : value;
  }
  for (const name of CHOICES) if (changed(name)) values[name] = String(form.get(name)).trim();
  for (const name of FLAGS) if (changed(name)) values[name] = form.get(name) === "1";
  for (const name of MODEL_LISTS) {
    if (changed(name)) values[name] = String(form.get(name)).split("\n").filter(Boolean);
  }
  if (Object.keys(values).length === 0) return { saved: true, at: Date.now() };
  try {
    await apiChangeSettings(values);
  } catch (err) {
    return refused(err, "settings.save");
  }
  return done();
}

export async function saveProviderKey(_: SettingsState, form: FormData): Promise<SettingsState> {
  if (!(await getAdminProfile())) return invalid("failed");
  const key = String(form.get("key") ?? "").trim();
  if (!key) return invalid("invalid", "provider_key");
  try {
    await apiSaveProviderKey(String(form.get("provider") ?? ""), key);
  } catch (err) {
    return refused(err, "settings.providerKey.save");
  }
  return done();
}

export async function removeProviderKey(): Promise<void> {
  if (!(await getAdminProfile())) return;
  await apiRemoveProviderKey();
  revalidatePath("/", "layout");
}

export async function inviteUser(_: SettingsState, form: FormData): Promise<SettingsState> {
  if (!(await getAdminProfile())) return invalid("failed");
  const email = String(form.get("email") ?? "").trim().toLowerCase();
  const tier = String(form.get("tier") ?? "");
  if (!EMAIL.test(email)) return invalid("email", "email");
  if (!TIERS.includes(tier)) return invalid("invalid", "tier");
  try {
    await apiInviteUser({ owner_id: ownerId(email), email, tier: tier as UsageTier });
  } catch (err) {
    return refused(err, "user.invite");
  }
  return done();
}

/** One user's row: the tier, the approver mark and a cap of their own. */
export async function changeUser(_: SettingsState, form: FormData): Promise<SettingsState> {
  const admin = await getAdminProfile();
  if (!admin) return invalid("failed");
  const tier = String(form.get("tier") ?? "");
  if (!TIERS.includes(tier)) return invalid("invalid", "tier");
  const raw = String(form.get("cap") ?? "").trim();
  const body: Parameters<typeof apiChangeUser>[1] = { approver: form.get("approver") === "1" };
  // A tier nobody gave follows the installation's default, and goes on doing so.
  if (tier !== form.get("was:tier")) body.tier = tier as UsageTier;
  // Sent only when it was typed over: what was shown is a rounded amount.
  if (form.has("cap") && raw !== String(form.get("was:cap") ?? "")) {
    const eur = raw ? parseAmount(raw) : null;
    if (raw && eur === null) return invalid("number", "cap");
    body.cap_usd = eur === null ? null : eurToUsd(eur, admin.usd_eur_rate, Number(form.get("bound:cap")) || null);
  }
  try {
    await apiChangeUser(String(form.get("owner") ?? ""), body);
  } catch (err) {
    return refused(err, "user.change");
  }
  return done();
}

export async function removeUser(_: SettingsState, form: FormData): Promise<SettingsState> {
  if (!(await getAdminProfile())) return invalid("failed");
  try {
    await apiRemoveUser(String(form.get("owner") ?? ""));
  } catch (err) {
    return refused(err, "user.remove");
  }
  return done();
}
