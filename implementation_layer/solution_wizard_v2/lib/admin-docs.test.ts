import { describe, expect, it } from "vitest";
import { ADMIN_DOCS, adminDocOf, readAdminDoc } from "./admin-docs";

const LOCALES = ["fi", "en"] as const;
const all = ADMIN_DOCS.flatMap((doc) => LOCALES.map((locale) => ({ doc, locale })));
const shape = (text: string) =>
  text
    .split("\n")
    .filter((line) => /^(#{1,6} |\||```|- |\d+\. )/.test(line))
    .map((line) => line.match(/^(#{1,6} |\||```|- |\d+\. )/)![1]);

describe("admin documentation", () => {
  it.each(all)("$doc ($locale) names no hosting platform, address, environment or project status", async ({ doc, locale }) => {
    const text = await readAdminDoc(doc, locale);
    expect(text).toMatch(/^# \S/);
    expect(text).not.toMatch(/rahti|openshift|\boc \w|\bcsc\b|https?:\/\/|\bs4\b|staging|namespace|localhost/i);
    expect(text).not.toMatch(/\bWP\d|milestone|sprint|hackathon|#\d+|\b20\d\d\b|\d+\.\d+\.\d+/i);
  });

  it.each(ADMIN_DOCS)("%s has the same parts in both languages", async (doc) => {
    expect(shape(await readAdminDoc(doc, "fi"))).toEqual(shape(await readAdminDoc(doc, "en")));
  });

  it("opens the first document for a name that is not one", () => {
    expect(adminDocOf("security")).toBe("security");
    expect(adminDocOf(undefined)).toBe("architecture");
    expect(adminDocOf("../../package")).toBe("architecture");
    expect(adminDocOf(["security", "aiops"])).toBe("architecture");
  });
});
