import { notFound } from "next/navigation";
import { UploadReviews } from "@/components/settings/upload-reviews";
import { getI18n } from "@/lib/i18n";
import { getAdminProfile } from "@/lib/profile";
import { UPLOAD_REVIEW_STRINGS } from "@/lib/upload-review";
import { apiGetUploadReviews } from "@/lib/wizard-api-client";

/** The uploads the content check refused and whose users asked for a review. */
export default async function RefusedFilesPage() {
  if (!(await getAdminProfile())) notFound();
  const { locale } = await getI18n();
  const { waiting, kept_days } = await apiGetUploadReviews();
  return <UploadReviews waiting={waiting} keptDays={kept_days} s={UPLOAD_REVIEW_STRINGS[locale].admin} locale={locale} />;
}
