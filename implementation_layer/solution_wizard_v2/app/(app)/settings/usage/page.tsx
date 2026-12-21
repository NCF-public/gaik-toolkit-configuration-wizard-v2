import Link from "next/link";
import { notFound } from "next/navigation";
import { Group, Meter, Row } from "@/components/settings/parts";
import { fillTemplate } from "@/lib/chat-template";
import { getI18n } from "@/lib/i18n";
import { formatEur, usdToEur } from "@/lib/money";
import { getAdminProfile } from "@/lib/profile";
import { resetText } from "@/lib/reset-date";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiUsage } from "@/lib/wizard-api-client";

/** What has been spent: amounts and sessions' names, never what was written. */
export default async function UsagePage() {
  if (!(await getAdminProfile())) notFound();
  const { locale } = await getI18n();
  const s = TIER_STRINGS[locale];
  const usage = await apiUsage();
  const eur = (usd: number) => formatEur(usdToEur(usd, usage.usd_eur_rate), locale);
  const meter = (used: number, cap: number | null, label: string) => (
    <Meter
      used={used}
      cap={cap}
      warnRatio={usage.warn_ratio}
      text={cap === null ? eur(used) : fillTemplate(s.mine.usedOf, { used: eur(used), cap: eur(cap) })}
      near={s.mine.nearCap}
      full={s.mine.capFull}
      label={label}
    />
  );
  return (
    <>
      <p className="mb-6 text-sm text-text-secondary">{s.usage.private}</p>
      <Group title={fillTemplate(s.usage.deployment, { month: usage.month })} testId="usage-deployment">
        <Row label={s.usage.used}>
          {meter(usage.deployment_used_usd, usage.deployment_cap_usd, s.usage.used)}
        </Row>
      </Group>
      <Group title={s.usage.users} testId="usage-users">
        {usage.users.length === 0 && <p className="py-3 text-sm text-text-muted">{s.usage.noUsers}</p>}
        {usage.users.map((user) => (
          <Row
            key={user.owner_id}
            label={<span className="break-words">{user.email ?? s.users.unknown}</span>}
            hint={`${s.tiers[user.tier]} · ${resetText(usage.cap_resets_on, s.mine, locale)}`}
          >
            {meter(user.used_usd, user.cap_usd, user.email ?? s.users.unknown)}
          </Row>
        ))}
      </Group>
      <p className="mt-2 text-sm">
        <Link href="/settings/users" className="text-brand-text underline-offset-2 hover:underline">
          {s.usage.changeCaps}
        </Link>
      </p>
      <Group title={s.usage.sessions} testId="usage-sessions">
        {usage.sessions.length === 0 && <p className="py-3 text-sm text-text-muted">{s.usage.noSessions}</p>}
        {usage.sessions.map((session) => (
          <Row
            key={session.id}
            label={<span className="break-words">{session.title}</span>}
            hint={session.email ?? s.users.unknown}
          >
            {meter(session.used_usd, session.cap_usd, session.title)}
          </Row>
        ))}
      </Group>
      {usage.more_sessions && <p className="mt-2 text-xs text-text-muted">{s.usage.more}</p>}
    </>
  );
}
