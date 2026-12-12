import { notFound } from "next/navigation";
import { InviteForm, UserRow } from "@/components/settings/users-view";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { apiListUsers } from "@/lib/wizard-api-client";

export default async function UsersPage() {
  const profile = await getAdminProfile();
  if (!profile) notFound();
  const { locale } = await getI18n();
  const s = TIER_STRINGS[locale];
  const { users, gate_approval, approvers, highest_cap_usd, caps_locked } = await apiListUsers();
  return (
    <>
      <InviteForm s={s} />
      <p className="mt-6 text-sm text-text-secondary">
        {s.users.intro}
        {gate_approval === "self" && approvers > 0 && ` ${s.users.approverNoEffect}`}
      </p>
      <ul className="mt-2 divide-y divide-border border-y border-border">
        {users.map((user) => (
          <UserRow
            // The fields start again from what was stored.
            key={[user.owner_id, user.tier, user.approver, user.cap_usd].join("|")}
            user={user}
            highestCap={highest_cap_usd}
            capsLocked={caps_locked}
            rate={profile.usd_eur_rate}
            s={s}
            locale={locale}
          />
        ))}
      </ul>
    </>
  );
}
