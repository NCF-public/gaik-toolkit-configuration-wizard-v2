"use server";

import { revalidatePath } from "next/cache";
import type { SettingsState } from "@/app/settings-actions";
import { logger } from "@/lib/logger";
import { getAdminProfile } from "@/lib/profile";
import { parseLanguages } from "@/lib/transcription";
import {
  apiRemoveTranscriptionServer,
  apiSaveTranscriptionOptions,
  apiSaveTranscriptionServer,
  apiTestTranscriptionServer,
  WizardApiError,
} from "@/lib/wizard-api-client";

const PAGE = "/settings/transcription";
const no = (error: string): SettingsState => ({ error, at: Date.now() });

function refused(err: unknown, what: string): SettingsState {
  if (err instanceof WizardApiError && err.status === 404) return no("not_found");
  if (err instanceof WizardApiError && err.code && err.status < 500) return no(err.code);
  logger.error({ err }, `${what} failed`);
  return no("failed");
}

const done = (): SettingsState => {
  revalidatePath(PAGE);
  return { saved: true, at: Date.now() };
};

export async function saveTranscriptionServer(_: SettingsState, form: FormData): Promise<SettingsState> {
  if (!(await getAdminProfile())) return no("failed");
  const text = (name: string) => String(form.get(name) ?? "").trim();
  const languages = parseLanguages(text("languages"));
  if (languages === null) return no("languages");
  try {
    await apiSaveTranscriptionServer(text("id") || null, {
      name: text("name"),
      address: text("address"),
      languages,
      processed: text("processed") === "own" ? "own" : "external",
      ...(text("key") ? { key: text("key") } : {}),
    });
  } catch (err) {
    return refused(err, "transcription.server.save");
  }
  return done();
}

export async function saveTranscriptionOptions(_: SettingsState, form: FormData): Promise<SettingsState> {
  if (!(await getAdminProfile())) return no("failed");
  const cloud = form.get("cloud") === "1";
  const chosen = String(form.get("default") ?? "") || null;
  try {
    // Turned off, the cloud model cannot stay the default.
    await apiSaveTranscriptionOptions(cloud, !cloud && chosen === "cloud" ? null : chosen);
  } catch (err) {
    return refused(err, "transcription.options.save");
  }
  return done();
}

export async function removeTranscriptionServer(form: FormData): Promise<void> {
  if (!(await getAdminProfile())) return;
  try {
    await apiRemoveTranscriptionServer(String(form.get("id") ?? ""));
  } catch (err) {
    // Gone already is what was asked for.
    if (!(err instanceof WizardApiError && err.status === 404)) throw err;
  }
  revalidatePath(PAGE);
}

/** A code of `tests` in lib/transcription-strings. */
export async function testTranscriptionServer(id: string): Promise<string> {
  if (!(await getAdminProfile())) return "failed";
  try {
    return (await apiTestTranscriptionServer(id)).result;
  } catch (err) {
    logger.error({ err }, "transcription.server.test failed");
    return "failed";
  }
}
