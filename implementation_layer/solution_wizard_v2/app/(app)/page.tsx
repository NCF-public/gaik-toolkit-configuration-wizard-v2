import { StartView, type StartChoices } from "@/components/start-view";
import { getI18n } from "@/lib/i18n";
import { modelName } from "@/lib/model-name";
import { getProfile } from "@/lib/profile";
import { TIER_STRINGS } from "@/lib/tier-strings";
import { UPLOAD_REVIEW_STRINGS } from "@/lib/upload-review";

/**
 * The start: one field. A session is created by the first message sent from
 * here (app/actions.ts), so nothing exists before the user has said what they
 * want to solve. The user's earlier sessions are in the sidebar beside it.
 */
export default async function StartPage() {
  const { locale, t } = await getI18n();
  const s = TIER_STRINGS[locale];
  const profile = await getProfile();
  // The default first: it is what a session gets when nothing is chosen.
  const choices: StartChoices | null = profile && {
    alwaysNonTechnical: profile.tier === "lite",
    models:
      profile.tier === "lite"
        ? []
        : [...profile.models]
            .sort((a, b) => Number(b.id === profile.default_model) - Number(a.id === profile.default_model))
            .map((m) => ({
              id: m.id,
              label: modelName(m.id),
              hint: m.id === profile.default_model ? s.modelDefault : "",
              effort: m.effort,
            })),
    efforts: profile.efforts.map((value) => ({ value, label: `${s.effortShort}: ${(s.efforts[value] ?? value).toLowerCase()}` })),
    defaultModel: profile.default_model,
    model: profile.preferences.model ?? profile.default_model,
    effort: profile.preferences.effort ?? "",
    labels: {
      model: s.model,
      effort: s.effort,
      effortDefault: `${s.effortShort}: ${s.effortDefault.toLowerCase()}`,
      notAllowed: s.errors.choice_not_allowed,
    },
  };
  return (
    <main
      id="main-content"
      className="scroll-thin relative flex min-h-0 flex-1 flex-col overflow-y-auto bg-surface"
    >
      <StartView
        choices={choices}
        labels={{
          panel: t.chatActivity.panel,
          inputLabel: t.chatInputLabel,
          send: t.chatSend,
          aiNotice: t.chatAiNotice,
          tooLong: t.chatErrors.tooLong,
          failed: t.startFailed,
          sessionLimit: t.sessionLimit,
          attach: t.chatAttach,
          personalData: UPLOAD_REVIEW_STRINGS[locale].personalData,
        }}
      />
    </main>
  );
}
