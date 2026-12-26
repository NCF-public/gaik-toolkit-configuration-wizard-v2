"use client";

import { useActionState } from "react";
import { decideUploadReview, type ReviewState } from "@/app/upload-review-actions";
import { Icon } from "@/components/icons";
import { fillTemplate } from "@/lib/chat-template";
import { formatSize } from "@/lib/poc-run-output";
import type { UploadReviewStrings } from "@/lib/upload-review";
import type { ApiUploadReview } from "@/lib/wizard-api-client";

type Strings = UploadReviewStrings["admin"];

/** Refused files that wait for an admin: what the check said, the user's note, and the decision. */
export function UploadReviews({
  waiting,
  keptDays,
  s,
  locale,
}: {
  waiting: ApiUploadReview[];
  keptDays: number;
  s: Strings;
  locale: "fi" | "en";
}) {
  return (
    <div data-testid="upload-reviews">
      <p className="text-sm text-text-secondary">{fillTemplate(s.intro, { days: String(keptDays) })}</p>
      {waiting.length === 0 ? (
        <p className="mt-6 text-sm text-text">{s.none}</p>
      ) : (
        <>
          <p className="mt-4 flex items-start gap-2 text-sm text-warning-text">
            <Icon name="circleAlert" size={16} className="mt-0.5 shrink-0" />
            {s.warning}
          </p>
          <ul className="mt-4 divide-y divide-border border-y border-border">
            {waiting.map((review) => (
              <Review key={review.reference} review={review} s={s} locale={locale} />
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function Review({ review, s, locale }: { review: ApiUploadReview; s: Strings; locale: "fi" | "en" }) {
  const [state, decide, busy] = useActionState<ReviewState, FormData>(decideUploadReview, {});
  const time = new Date(review.asked_at).toLocaleString(locale === "fi" ? "fi-FI" : "en-GB", {
    dateStyle: "short",
    timeStyle: "short",
    timeZone: "Europe/Helsinki",
  });
  const category = s.categories[review.category] ?? review.category;
  return (
    <li className="py-4 text-sm" data-testid="upload-review">
      <p className="font-medium text-text">
        {/* A file that could not be checked has no level. */}
        {review.severity > 0 ? fillTemplate(s.severity, { category, level: String(review.severity) }) : category}
      </p>
      <p className="mt-0.5 break-words text-text-secondary">
        {review.email ?? s.unknownUser} · {review.kind.toUpperCase()} · {formatSize(review.size)} ·{" "}
        {fillTemplate(s.asked, { time })}
      </p>
      {review.note && (
        <p className="mt-2 whitespace-pre-line break-words text-text">
          <span className="text-text-muted">{s.note}: </span>
          {review.note}
        </p>
      )}
      {!review.file_kept && <p className="mt-2 text-warning-text">{s.gone}</p>}
      <form action={decide} className="mt-3 flex flex-wrap items-center gap-2">
        <input type="hidden" name="reference" value={review.reference} />
        {review.file_kept && (
          <a className="btn-secondary" href={`/api/admin/upload-reviews/${review.reference}/file`} download>
            {s.download}
          </a>
        )}
        <button type="submit" name="decision" value="allowed" disabled={busy} className="btn-secondary">
          {s.allow}
        </button>
        <button type="submit" name="decision" value="upheld" disabled={busy} className="btn-secondary">
          {s.uphold}
        </button>
        <span role="status" className="text-danger-text">
          {state.error && s[state.error]}
        </span>
      </form>
    </li>
  );
}
