/**
 * A user's thumb on one PoC test run, with an optional comment (M4).
 *
 * wizard_api takes it at `POST /sessions/{id}/runs/{run_id}/rating` and keeps
 * it against the session's blueprint version, with phone numbers and e-mail
 * addresses taken out of the comment; rating the same run again replaces it.
 * It asks only in a session whose user allowed storing (409
 * `rating_not_asked` otherwise). `GET /sessions/{id}/ratings` lists them.
 *
 * Shared by the proxy routes and the PoC tab: no server imports here.
 */

export const RATING_VALUES = ["up", "down"] as const;
export type RatingValue = (typeof RATING_VALUES)[number];

/** The longest comment wizard_api takes, counted in characters as Python counts them. */
export const RATING_COMMENT_MAX = 1000;

export type RatingBody = { rating: RatingValue; comment: string | null };

export type RunRating = {
  runId: string;
  rating: RatingValue;
  /** As wizard_api kept it: phone numbers and e-mail addresses replaced by a marker. */
  comment: string | null;
  blueprintVersion: number | null;
  ratedAt: string | null;
};

/** The refusal wizard_api gives in a session whose user did not allow storing. */
export const RATING_NOT_ASKED = "rating_not_asked";

const isRatingValue = (v: unknown): v is RatingValue =>
  typeof v === "string" && (RATING_VALUES as readonly string[]).includes(v);

/** Characters, not UTF-16 units: an emoji is one, as wizard_api counts it. */
export function commentLength(comment: string): number {
  return [...comment].length;
}

/**
 * The body to send on, or null when it is not one wizard_api takes: a thumb
 * other than up or down, a comment that is not text, or one over the limit.
 * A blank comment is no comment.
 */
export function ratingBody(raw: unknown): RatingBody | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const { rating, comment } = raw as Record<string, unknown>;
  if (!isRatingValue(rating)) return null;
  if (comment === undefined || comment === null) return { rating, comment: null };
  if (typeof comment !== "string") return null;
  const trimmed = comment.trim();
  if (commentLength(trimmed) > RATING_COMMENT_MAX) return null;
  return { rating, comment: trimmed || null };
}

/** One rating as wizard_api answers it, or null for anything else. */
export function runRating(raw: unknown): RunRating | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (typeof r.run_id !== "string" || !r.run_id || !isRatingValue(r.rating)) return null;
  return {
    runId: r.run_id,
    rating: r.rating,
    comment: typeof r.comment === "string" && r.comment ? r.comment : null,
    blueprintVersion: typeof r.blueprint_version === "number" ? r.blueprint_version : null,
    ratedAt: typeof r.rated_at === "string" ? r.rated_at : null,
  };
}

/** The ratings of a session, by run; the last one of a run stands. */
export function ratingsByRun(raw: unknown): Record<string, RunRating> {
  const list = Array.isArray(raw) ? raw : [];
  const out: Record<string, RunRating> = {};
  for (const item of list) {
    const rating = runRating(item);
    if (rating) out[rating.runId] = rating;
  }
  return out;
}

/** The rating in wizard_api's own shape, as the proxy routes answer the page. */
export function ratingJson(rating: RunRating) {
  return {
    run_id: rating.runId,
    rating: rating.rating,
    comment: rating.comment,
    blueprint_version: rating.blueprintVersion,
    rated_at: rating.ratedAt,
  };
}
