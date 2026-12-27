import { notFound } from "next/navigation";
import { SettingsNav } from "@/components/settings/settings-nav";
import { getI18n } from "@/lib/i18n";
import { getProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { TRANSCRIPTION_STRINGS } from "@/lib/transcription-strings";
import { UPLOAD_REVIEW_STRINGS } from "@/lib/upload-review";

export default async function SettingsLayout({ children }: { children: React.ReactNode }) {
  const profile = await getProfile();
  if (!profile) notFound();
  const { locale } = await getI18n();
  const s = TIER_STRINGS[locale];
  return (
    <main id="main-content" className="scroll-thin min-h-0 flex-1 overflow-y-auto max-lg:mt-12">
      <div className="mx-auto w-full max-w-3xl px-4 pb-16 pt-2 sm:px-6 lg:pt-8">
        <h1 className="text-xl font-semibold tracking-tight text-text-strong">{s.settings}</h1>
        <div className="mt-4 border-b border-border">
          {profile.admin && (
            <SettingsNav
              label={s.settings}
              tabs={[
                { href: "/settings", label: s.tabs.mine },
                { href: "/settings/organisation", label: s.tabs.organisation },
                { href: "/settings/transcription", label: TRANSCRIPTION_STRINGS[locale].tab },
                { href: "/settings/users", label: s.tabs.users },
                { href: "/settings/refused-files", label: UPLOAD_REVIEW_STRINGS[locale].admin.tab },
                { href: "/settings/usage", label: s.tabs.usage },
                { href: "/settings/documentation", label: s.tabs.documentation },
              ]}
            />
          )}
        </div>
        <div className="mt-6">{children}</div>
      </div>
    </main>
  );
}
