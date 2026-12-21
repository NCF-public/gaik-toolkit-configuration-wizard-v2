import { readFileSync } from "node:fs";
import { join } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { RunRating } from "@/components/run-rating";
import { dictionary } from "./i18n";
import type { RunRating as SavedRating } from "./run-rating";

// The first render of the thumbs (no effects run here): what a screen reader
// and a keyboard get, and the saved thumb marked. Clicking, the comment box and
// sending are in e2e/run-rating.spec.ts.

const render = (locale: "fi" | "en", initial: SavedRating | null = null, checkRecording = false) =>
  renderToStaticMarkup(
    createElement(RunRating, {
      sessionId: "s1",
      runId: "run-1",
      labels: dictionary(locale).runRating,
      initial,
      checkRecording,
    }),
  );

const saved: SavedRating = {
  runId: "run-1",
  rating: "down",
  comment: null,
  blueprintVersion: 2,
  ratedAt: "2026-12-17T10:00:00Z",
};

describe("RunRating", () => {
  it("offers two named buttons, neither pressed, in a group named by its question", () => {
    const html = render("fi");
    expect(html).toContain('role="group"');
    expect(html).toContain("Oliko tulos hyödyllinen?");
    expect(html).toMatch(/<button[^>]*type="button"[^>]*aria-pressed="false"[^>]*aria-label="Hyvä tulos"/);
    expect(html).toMatch(/<button[^>]*type="button"[^>]*aria-pressed="false"[^>]*aria-label="Huono tulos"/);
    // The comment box opens from a thumb, not before.
    expect(html).not.toContain("<textarea");
  });

  it("names the thumbs in English too", () => {
    const html = render("en");
    expect(html).toContain('aria-label="Good result"');
    expect(html).toContain('aria-label="Poor result"');
  });

  it("marks the saved thumb, and only that one", () => {
    const html = render("fi", saved);
    expect(html).toMatch(/aria-pressed="true"[^>]*aria-label="Huono tulos"/);
    expect(html).toMatch(/aria-pressed="false"[^>]*aria-label="Hyvä tulos"/);
  });

  it("says how to take a saved rating back, and keeps the comment button out of that announcement", () => {
    const html = render("fi", saved);
    const status = html.match(/<span role="status"[^>]*>(.*?)<\/span>/)?.[1] ?? "";
    expect(status).toBe("Voit poistaa arvion painamalla peukaloa uudelleen.");
    expect(status).not.toContain("<button");
    expect(html).toMatch(/<button[^>]*>Lisää kommentti<\/button>/);
  });

  it("shows nothing until it has read the storing answer, where the page did not know it", () => {
    expect(render("fi", null, true)).toBe("");
  });

  it("is shown by the PoC tab only where the user allowed storing", () => {
    // The page hands the storing answer down; the tab renders the thumbs only with it.
    const root = join(__dirname, "..");
    const page = readFileSync(join(root, "app/(app)/sessions/[id]/page.tsx"), "utf8");
    const panel = readFileSync(join(root, "components/workspace-panel.tsx"), "utf8");
    expect(page).toMatch(/runRatingAsked=\{\s*session\.recording === "stored" \? true : session\.recording === "not_asked" \? "check" : false\s*\}/);
    expect(panel).toMatch(/\{runRatingAsked && runOutput\?\.runId && \(\s*<div[^>]*>\s*<RunRating/);
  });
});
