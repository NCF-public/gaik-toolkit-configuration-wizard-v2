import Link from "next/link";
import { notFound } from "next/navigation";
import { getCurrentUser } from "@/lib/current-user";
import { LOCALES, dictionary, getI18n } from "@/lib/i18n";
import { SessionUnavailable } from "@/components/session-unavailable";
import { openSessionForUser } from "@/lib/session-access";
import { shownSessionTitle } from "@/lib/session-title";
import { CASE_STRINGS } from "@/lib/case-strings";
import { UPLOAD_REVIEW_STRINGS } from "@/lib/upload-review";
import { UploadReviewStatus } from "@/components/upload-appeal";
import { getContentCheckEnabled, getUploadReviews } from "@/lib/wizard-api-client";
import { CaseWorkflow } from "@/components/case-workflow";
import { SessionBar } from "@/components/session-bar";

/** The generated solution in use: cases run through the solution's own process. */
export default async function CasesPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  const user = await getCurrentUser();
  const { locale, t } = await getI18n();
  const session = user ? await openSessionForUser(id, user.email) : undefined;
  if (session === "unavailable") {
    return <SessionUnavailable title={t.sessionUnavailable} hint={t.sessionUnavailableHint} />;
  }
  if (!session) notFound();
  const s = CASE_STRINGS[locale];
  const [contentCheck, uploadReviews] = await Promise.all([getContentCheckEnabled(), getUploadReviews(id)]);
  // A session never named reads "Untitled session" above the solution's own
  // name; the blueprint's name stands in for it (lib/session-title).
  const title = shownSessionTitle(
    session.title,
    session.blueprint.name,
    LOCALES.map((l) => dictionary(l).untitledSession),
  );

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* The page's heading is the session, and leads back to it. */}
      <SessionBar
        title={
          <Link
            href={`/sessions/${id}?tab=poc`}
            className="rounded-sm transition-colors hover:text-brand-text"
          >
            {title}
          </Link>
        }
      />
      <main id="main-content" className="scroll-thin min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-6xl px-4 py-5 sm:px-6">
          <UploadReviewStatus sessionId={id} reviews={uploadReviews} s={UPLOAD_REVIEW_STRINGS[locale]} />
          <CaseWorkflow
            sessionId={id}
            strings={s}
            dateLocale={locale === "fi" ? "fi-FI" : "en-GB"}
            busyMessage={t.pocRunBusy}
            contentCheck={contentCheck}
            uploadReview={UPLOAD_REVIEW_STRINGS[locale]}
          />
        </div>
      </main>
    </div>
  );
}
