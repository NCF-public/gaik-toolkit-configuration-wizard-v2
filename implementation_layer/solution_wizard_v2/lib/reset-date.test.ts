import { describe, expect, it } from "vitest";
import { resetText, weekdayName } from "./reset-date";
import { TIER_STRINGS } from "./tier-strings";

describe("when usage resets", () => {
  it("names the day wizard_api gave, whatever the server's time zone", () => {
    expect(resetText("2027-01-01", TIER_STRINGS.fi.mine, "fi")).toBe("nollautuu 1.1.2027");
    expect(resetText("2027-01-01", TIER_STRINGS.en.mine, "en")).toBe("resets on 1 January 2027");
    expect(resetText(null, TIER_STRINGS.fi.mine, "fi")).toBe("ei nollaudu");
  });
  it("counts weekdays from Monday", () => {
    expect([weekdayName(1, "fi"), weekdayName(7, "fi")]).toEqual(["maanantai", "sunnuntai"]);
    expect([weekdayName(1, "en"), weekdayName(7, "en")]).toEqual(["Monday", "Sunday"]);
  });
});
