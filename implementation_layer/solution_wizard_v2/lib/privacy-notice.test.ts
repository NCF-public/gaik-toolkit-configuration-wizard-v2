import { describe, expect, it } from "vitest";
import { config } from "@/proxy";
import { privacyNotice } from "@/lib/privacy-notice";
import { isPublicPage } from "@/lib/public-pages";

const COMPLETE = {
  WIZARD_PRIVACY_CONTROLLER: "Example Oy",
  WIZARD_PRIVACY_CONTACT: "privacy@example.com",
  WIZARD_PRIVACY_LEGAL_BASIS: "Legitimate interest",
};
const text = (locale: "fi" | "en", env = {}) => JSON.stringify(privacyNotice(locale, env));

describe("privacy notice", () => {
  it("names only the services the application runs on (no Allas: nothing is stored there)", () => {
    for (const locale of ["fi", "en"] as const) {
      expect(text(locale, COMPLETE)).toContain("Rahti");
      expect(text(locale, COMPLETE)).not.toContain("Allas");
      // The account email lives with the sign-in service, which the notice names.
      expect(text(locale, COMPLETE)).toMatch(locale === "fi" ? /kirjautumispalvelu/ : /sign-in service/);
    }
  });

  it("is a draft until the deployment names the controller, contact and legal basis", () => {
    for (const locale of ["fi", "en"] as const) {
      expect(privacyNotice(locale, {}).draftNote).not.toBeNull();
      expect(
        privacyNotice(locale, { ...COMPLETE, WIZARD_PRIVACY_CONTACT: " " }).draftNote,
      ).not.toBeNull();
      expect(privacyNotice(locale, COMPLETE).draftNote).toBeNull();
    }
  });

  it("shows what the deployment set", () => {
    for (const value of Object.values(COMPLETE)) {
      expect(text("fi", COMPLETE)).toContain(value);
      expect(text("en", COMPLETE)).toContain(value);
    }
  });

  it("always says how uploads are checked when the check is in use, and never calls a file safe", () => {
    const words = { en: "When the check is in use", fi: "Kun tarkistus on käytössä" };
    for (const locale of ["fi", "en"] as const) {
      const on = text(locale);
      expect(on).toContain("Azure AI Content Safety");
      expect(on).toContain(words[locale]);
      expect(on.toLowerCase()).not.toMatch(/turvallinen|\bsafe\b/);
    }
  });

  it("says what a refusal record holds and how long it and an appealed file are kept", () => {
    const en = text("en");
    for (const held of ["user id", "session and case ids", "type, size and checksum", "category and level", "the time", "your note"]) {
      expect(en).toContain(held);
    }
    expect(en).toContain("removed with the session, and after 90 days at most");
    expect(en).toContain("at most 14 days");
    const fi = text("fi");
    for (const held of ["käyttäjätunnuksesi", "session ja tapauksen tunnukset", "tyyppi, koko ja tarkistussumma", "luokka ja taso", "aika", "viestisi"]) {
      expect(fi).toContain(held);
    }
    expect(fi).toContain("session mukana ja viimeistään 90 päivän kuluttua");
    expect(fi).toContain("enintään 14 päivää");
  });

  it("has the same sections in both languages", () => {
    const shape = (locale: "fi" | "en") =>
      privacyNotice(locale, {}).sections.map((s) => [Boolean(s.text), s.items?.length ?? 0]);
    expect(shape("fi")).toEqual(shape("en"));
  });
});

describe("who can read it", () => {
  it("is open without signing in, and nothing below it is", () => {
    expect(isPublicPage("/privacy")).toBe(true);
    expect(isPublicPage("/login")).toBe(true);
    expect(isPublicPage("/privacy/other")).toBe(false);
    expect(isPublicPage("/privacy-policy")).toBe(false);
    expect(isPublicPage("/")).toBe(false);
    expect(isPublicPage("/sessions/abc")).toBe(false);
  });

  it("still goes through the proxy", () => {
    expect(config.matcher.some((m) => new RegExp(`^${m}$`).test("/privacy"))).toBe(true);
  });
});
