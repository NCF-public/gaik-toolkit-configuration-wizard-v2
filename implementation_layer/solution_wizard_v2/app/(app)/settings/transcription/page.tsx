import { notFound } from "next/navigation";
import { TranscriptionSettings } from "@/components/settings/transcription-settings";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { TRANSCRIPTION_STRINGS } from "@/lib/transcription-strings";
import { apiGetTranscriptionSettings } from "@/lib/wizard-api-client";

export default async function TranscriptionSettingsPage() {
  if (!(await getAdminProfile())) notFound();
  const { locale } = await getI18n();
  return (
    <TranscriptionSettings
      data={await apiGetTranscriptionSettings()}
      t={TRANSCRIPTION_STRINGS[locale]}
      s={TIER_STRINGS[locale]}
      locale={locale}
    />
  );
}
