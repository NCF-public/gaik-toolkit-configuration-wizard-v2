import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SECURITY_TXT, isPublicPage } from "./public-pages";

describe("isPublicPage", () => {
  it("opens the sign-in page, the privacy notice and the security contact", () => {
    for (const path of ["/login", "/login/callback", "/privacy", SECURITY_TXT]) {
      expect(isPublicPage(path)).toBe(true);
    }
  });

  it("keeps everything else behind the sign-in", () => {
    for (const path of ["/", "/sessions", "/.well-known/other.txt", "/.well-known/security.txt/x"]) {
      expect(isPublicPage(path)).toBe(false);
    }
  });
});

describe("security.txt", () => {
  const text = readFileSync(join(__dirname, "..", "public", SECURITY_TXT), "utf8");
  const field = (name: string) =>
    text
      .split("\n")
      .filter((line) => line.startsWith(`${name}: `))
      .map((line) => line.slice(name.length + 2).trim());

  it("names the private reporting channel and the policy over HTTPS", () => {
    expect(field("Contact")).toEqual([
      "https://github.com/NCF-public/gaik-toolkit-configuration-wizard-v2/security/advisories/new",
    ]);
    expect(field("Policy")[0]).toMatch(/^https:\/\/.*SECURITY\.md$/);
  });

  it("has one Expires, in the future and within the year RFC 9116 recommends from now", () => {
    const expires = field("Expires");
    expect(expires).toHaveLength(1);
    const when = Date.parse(expires[0]);
    expect(when).toBeGreaterThan(Date.now());
    // Renew it before it lapses: a lapsed file tells reporters not to trust it.
    expect(when - Date.now()).toBeLessThan(400 * 24 * 60 * 60 * 1000);
  });
});
