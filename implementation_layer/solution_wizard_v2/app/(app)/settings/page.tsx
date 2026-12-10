import Link from "next/link";
import { notFound } from "next/navigation";
import { MyKey, MyPreferences } from "@/components/settings/my-settings";
import { Group, Meter, Row } from "@/components/settings/parts";
import { fillTemplate } from "@/lib/chat-template";
import { getI18n } from "@/lib/i18n";
import { formatEur, usdToEur } from "@/lib/money";
import { getProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiMyUsage } from "@/lib/wizard-api-client";

export default async function MySettingsPage() {
  const profile = await getProfile();
  if (!profile) notFound();
  const { locale, t } = await getI18n();
  const s = TIER_STRINGS[locale];
  const usage = await apiMyUsage();
  const eur = (usd: number) => formatEur(usdToEur(usd, profile.usd_eur_rate), locale);
  const cap = (usd: number | null) => (usd === null ? s.mine.noCap : eur(usd));
  const meter = (used: number, limit: number | null, label: string) => (
    <Meter
      used={used}
      cap={limit}
      warnRatio={profile.warn_ratio}
      text={
        limit === null
          ? fillTemplate(s.mine.usedOnly, { used: eur(used) })
          : fillTemplate(s.mine.usedOf, { used: eur(used), cap: eur(limit) })
      }
      near={s.mine.nearCap}
      full={s.mine.capFull}
      label={label}
    />
  );
  const marks = [
    s.tiers[profile.tier],
    ...(profile.admin ? [s.admin] : []),
    ...(profile.approver ? [s.approver] : []),
  ];

  return (
    <>
      <Group title={s.mine.tier}>
        <Row label={<span data-testid="my-tier">{marks.join(" · ")}</span>} hint={profile.tier === "lite" ? s.mine.liteModel : undefined}>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-text-muted">{s.mine.capUser}</dt>
            <dd className="tabular-nums">{cap(profile.caps.user_usd)}</dd>
            <dt className="text-text-muted">{s.mine.capSession}</dt>
            <dd className="tabular-nums">{cap(profile.caps.session_usd)}</dd>
          </dl>
        </Row>
        <Row label={s.mine.gateApproval}>
          <span className="text-sm text-text-secondary">{s.org.gateModes[profile.gate_approval]}</span>
        </Row>
        {(profile.own_key.allowed || profile.own_key.tail) && (
          <MyKey tail={profile.own_key.tail} allowed={profile.own_key.allowed} labels={t.ownKey} s={s} />
        )}
      </Group>

      {profile.tier !== "lite" && (
        <div className="mt-8">
          {/* Read again after a save made elsewhere. */}
          <MyPreferences key={JSON.stringify([profile.tier, profile.preferences, profile.caps.own_usd])} profile={profile} s={s} locale={locale} />
        </div>
      )}

      <div className="mt-8">
        <Group title={s.mine.usage} testId="my-usage">
          <Row label={s.mine.capUser}>{meter(profile.used_usd, profile.caps.user_usd, s.mine.usage)}</Row>
          {usage.sessions.map((session) => (
            <Row
              key={session.id}
              label={
                <Link href={`/sessions/${session.id}`} className="break-words hover:text-brand-text">
                  {session.title}
                </Link>
              }
            >
              {meter(session.used_usd, usage.session_cap_usd, session.title)}
            </Row>
          ))}
          <Row label={s.mine.sessions}>
            <span className="text-sm tabular-nums text-text-secondary">
              {usage.max_sessions === null ? usage.sessions.length : `${usage.sessions.length} / ${usage.max_sessions}`}
            </span>
          </Row>
          <Row label={s.mine.agents}>
            <span className="text-sm tabular-nums text-text-secondary">{`${usage.live_agents} / ${usage.max_live_agents}`}</span>
          </Row>
        </Group>
      </div>
    </>
  );
}
