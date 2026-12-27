import { notFound } from "next/navigation";
import { OrganisationForm } from "@/components/settings/organisation-form";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiGetSettings, apiListUsers } from "@/lib/wizard-api-client";

export default async function OrganisationSettingsPage() {
  const profile = await getAdminProfile();
  if (!profile) notFound();
  const { locale } = await getI18n();
  const [data, users] = await Promise.all([apiGetSettings(), apiListUsers()]);
  return (
    <OrganisationForm
      // Read again after a save: the fields start from what is in force.
      key={JSON.stringify(data.settings.map((x) => x.value))}
      data={data}
      approvers={users.approvers}
      rate={profile.usd_eur_rate}
      s={TIER_STRINGS[locale]}
      locale={locale}
    />
  );
}
