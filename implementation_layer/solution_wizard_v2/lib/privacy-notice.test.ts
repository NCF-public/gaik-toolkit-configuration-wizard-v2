import { describe, expect, it } from "vitest";
import { config } from "@/proxy";
import { OWN_KEY_MAX_AGE_S } from "@/lib/own-key";
import { privacyNotice } from "@/lib/privacy-notice";
import { isPublicPage } from "@/lib/public-pages";
import { MAX_AGE_MS } from "@/lib/unsent-blueprint";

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
      expect(privacyNotice(locale, {}).draftNote).toMatch(
        locale === "fi" ? /^Versio [\d.]+, ei lopullinen\./ : /^Version [\d.]+, not final\./,
      );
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

  it("names the GAIK project only where the project runs the service", () => {
    for (const locale of ["fi", "en"] as const) {
      expect(text(locale)).not.toMatch(/Haaga-Helia/i);
      const own = { WIZARD_PRIVACY_OPERATOR: "gaik" };
      const contacts = privacyNotice(locale, own).sections[0].items ?? [];
      expect(contacts).toHaveLength(3);
      expect(contacts[0]).toContain("2029188-8");
      expect(contacts[1]).toContain("gaik.ai/contact-info");
      expect(contacts[2]).toContain("dpo@haaga-helia.fi");
      // The legal basis is still to be confirmed, so the notice is not final.
      expect(privacyNotice(locale, own).draftNote).not.toBeNull();
      // What the deployment sets goes before what the code knows.
      const set = privacyNotice(locale, { ...own, ...COMPLETE }).sections[0].items ?? [];
      expect(set[0]).toContain("Example Oy");
      expect(set[1]).toContain("privacy@example.com");
    }
  });

  it("shows a data protection officer only when there is one", () => {
    expect(privacyNotice("en", COMPLETE).sections[0].items).toHaveLength(2);
    expect(text("en", { ...COMPLETE, WIZARD_PRIVACY_DPO: "officer@example.com" })).toContain(
      "Data protection officer: officer@example.com",
    );
  });

  it("says what stays in the browser and for how long", () => {
    // The days are OWN_KEY_MAX_AGE_S's and the day MAX_AGE_MS's.
    expect(OWN_KEY_MAX_AGE_S).toBe(30 * 24 * 60 * 60);
    expect(MAX_AGE_MS).toBe(24 * 60 * 60 * 1000);
    expect(text("en")).toContain("encrypted, for 30 days at most");
    expect(text("en")).toContain("for a day at most");
    expect(text("fi")).toContain("salattuna enintään 30 päivää");
    expect(text("fi")).toContain("enintään vuorokauden");
  });

  it("says where an own key's calls go, with what, and what stays with the service", () => {
    expect(text("en")).toContain("outside the service's data processing agreement");
    expect(text("en")).toContain("the session's earlier messages");
    expect(text("en")).toContain("Schema generation and the PoC's test runs, apart from recordings, still use");
    expect(text("fi")).toContain("palvelun tietojenkäsittelysopimuksen ulkopuolella");
    expect(text("fi")).toContain("session aiemmat viestit");
    expect(text("fi")).toContain("Skeeman luonti ja PoC:n testiajot käyttävät äänitteitä lukuun ottamatta edelleen");
  });

  it("says where a web search's query goes, and that it holds no personal data", () => {
    expect(text("en")).toContain("search the web for current public facts");
    expect(text("en")).toContain("without personal data");
    expect(text("en")).toContain("A web search's query goes to the search service");
    expect(text("fi")).toContain("hakea verkosta ajantasaista julkista tietoa");
    expect(text("fi")).toContain("ilman henkilötietoja");
    expect(text("fi")).toContain("Verkkohaun hakulause menee sen tarjoajan hakupalveluun");
  });

  it("says what a run rating stores: the thumb, the comment without phone numbers and e-mail addresses, the session and its blueprint version", () => {
    const item = (locale: "fi" | "en", start: string) =>
      privacyNotice(locale, {}).sections.flatMap((s) => s.items ?? []).find((i) => i.startsWith(start)) ?? "";
    const en = item("en", "A rating you give a test run");
    for (const part of ["if you allowed storing", "thumb", "comment", "phone numbers and e-mail addresses removed", "session", "blueprint version"]) {
      expect(en).toContain(part);
    }
    const fi = item("fi", "Testiajolle antamasi arvio");
    for (const part of ["jos sallit tallennuksen", "peukku", "kommenttisi", "puhelinnumerot ja sähköpostiosoitteet on poistettu", "sessioon", "blueprint-versioon"]) {
      expect(fi).toContain(part);
    }
  });

  it("says which files' content is stored, what is removed from it and what stays", () => {
    const item = (locale: "fi" | "en", start: string) =>
      privacyNotice(locale, {}).sections.flatMap((s) => s.items ?? []).find((i) => i.startsWith(start)) ?? "";
    const en = item("en", "The content of the session's files");
    for (const part of ["if you allowed storing and the question said so", "text files you upload", "blueprint", "package", "test runs", "the PoC's answers", "approved record", "reviewer's role and comment", "names and other personal data stay", "a PDF"]) {
      expect(en).toContain(part);
    }
    const fi = item("fi", "Session tiedostojen sisältö");
    for (const part of ["jos sallit tallennuksen ja kysymyksessä niin sanottiin", "lataamasi tekstitiedostot", "blueprint", "paketti", "testiajojen", "PoC:n vastaukset", "hyväksytty tietue", "tarkastajan rooli ja kommentti", "nimet ja muut henkilötiedot jäävät", "PDF:n"]) {
      expect(fi).toContain(part);
    }
  });

  it("says who can read what is stored in the monitoring system, and that the summaries can be removed too", () => {
    const section = (locale: "fi" | "en", heading: string) =>
      privacyNotice(locale, {}).sections.find((s) => s.heading === heading)?.text ?? "";
    const en = section("en", "Recipients and location");
    for (const part of ["given access to the monitoring system can read", "text of your messages", "summaries of its own reasoning", "content of the session's files", "comments on test runs"]) {
      expect(en).toContain(part);
    }
    expect(section("en", "How long data is kept")).toContain("To have the text, the summaries or the content of files removed, use the contact above.");
    const fi = section("fi", "Vastaanottajat ja sijainti");
    for (const part of ["antanut pääsyn seurantajärjestelmään, voivat lukea", "viestiesi", "tiivistelmät omasta päättelystään", "session tiedostojen sisällön", "testiajoista antamasi kommentit"]) {
      expect(fi).toContain(part);
    }
    expect(section("fi", "Kuinka kauan tietoja säilytetään")).toContain("Jos haluat tekstin, tiivistelmät tai tiedostojen sisällön poistettaviksi");
  });

  it("says where a recording goes, who chooses that, and that its text can go further", () => {
    for (const part of [
      "Recordings you give to a test run or a case",
      "other people's personal data",
      "sent to a transcription service",
      "You choose the service in the PoC tab",
      "the organisation's default is used",
      "The choice covers the recording only",
      "how long it keeps the audio",
      "test runs, apart from recordings, stay with",
      "the assistant reads the run's log and results, which can include the recording's text",
      "on your own API key to the provider you chose",
    ]) {
      expect(text("en")).toContain(part);
    }
    for (const part of [
      "Äänitteet, jotka annat testiajolle tai tapaukselle",
      "muiden ihmisten henkilötietoja",
      "lähetetään litterointipalveluun",
      "Valitset palvelun PoC-välilehdellä",
      "käytetään organisaation oletusta",
      "Valinta koskee vain äänitettä",
      "kuinka kauan se säilyttää ääntä",
      "pysyvät äänitteitä lukuun ottamatta",
      "avustaja lukee ajon lokin ja tulokset, joissa voi olla äänitteen teksti",
      "omalla API-avaimellasi valitsemallesi palveluntarjoajalle",
    ]) {
      expect(text("fi")).toContain(part);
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
