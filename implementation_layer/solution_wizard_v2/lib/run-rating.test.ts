import { describe, expect, it } from "vitest";
import {
  RATING_COMMENT_MAX,
  commentLength,
  ratingBody,
  ratingJson,
  ratingsByRun,
  runRating,
} from "@/lib/run-rating";

describe("ratingBody", () => {
  it.each(["up", "down"])("takes the thumb %s alone", (rating) => {
    expect(ratingBody({ rating })).toEqual({ rating, comment: null });
    expect(ratingBody({ rating, comment: null })).toEqual({ rating, comment: null });
  });

  it("keeps a comment, trimmed, and takes a blank one as none", () => {
    expect(ratingBody({ rating: "up", comment: "  Hyvä tulos \n" })).toEqual({ rating: "up", comment: "Hyvä tulos" });
    expect(ratingBody({ rating: "down", comment: "   " })).toEqual({ rating: "down", comment: null });
  });

  it.each([
    ["no thumb", {}],
    ["another value", { rating: "meh" }],
    ["a number", { rating: 5 }],
    ["a comment that is not text", { rating: "up", comment: 12 }],
    ["not an object", "up"],
    ["a list", ["up"]],
    ["nothing", null],
  ])("refuses %s", (_name, body) => {
    expect(ratingBody(body)).toBeNull();
  });

  it("takes a comment of exactly the limit and refuses one character more", () => {
    expect(ratingBody({ rating: "up", comment: "a".repeat(RATING_COMMENT_MAX) })?.comment).toHaveLength(RATING_COMMENT_MAX);
    expect(ratingBody({ rating: "up", comment: "a".repeat(RATING_COMMENT_MAX + 1) })).toBeNull();
  });

  it("counts characters as wizard_api does, not UTF-16 units", () => {
    expect(commentLength("👍👍")).toBe(2);
    const emojis = "👍".repeat(RATING_COMMENT_MAX);
    expect(ratingBody({ rating: "up", comment: emojis })?.comment).toBe(emojis);
  });
});

describe("runRating and ratingsByRun", () => {
  const answer = {
    run_id: "run-1",
    rating: "down",
    comment: "Soita [poistettu]",
    blueprint_version: 3,
    rated_at: "2026-12-17T10:00:00Z",
  };

  it("reads wizard_api's answer and gives it back in the same shape", () => {
    const rating = runRating(answer);
    expect(rating).toEqual({
      runId: "run-1",
      rating: "down",
      comment: "Soita [poistettu]",
      blueprintVersion: 3,
      ratedAt: "2026-12-17T10:00:00Z",
    });
    expect(ratingJson(rating!)).toEqual(answer);
  });

  it("refuses a rating without a run or with an unknown thumb", () => {
    expect(runRating({ ...answer, run_id: "" })).toBeNull();
    expect(runRating({ ...answer, rating: "sideways" })).toBeNull();
    expect(runRating(null)).toBeNull();
  });

  it("lists the ratings by run, the last of a run standing, and skips what it cannot read", () => {
    const byRun = ratingsByRun([
      answer,
      { run_id: "run-2", rating: "up", comment: null, blueprint_version: null, rated_at: null },
      { run_id: "run-1", rating: "up" },
      "junk",
    ]);
    expect(Object.keys(byRun)).toEqual(["run-1", "run-2"]);
    expect(byRun["run-1"].rating).toBe("up");
    expect(byRun["run-2"].comment).toBeNull();
    expect(ratingsByRun({ items: [] })).toEqual({});
  });
});
