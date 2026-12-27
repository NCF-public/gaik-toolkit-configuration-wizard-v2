import { describe, expect, it } from "vitest";
import { amountInput, eurToUsd, formatEur, parseAmount, usdToEur } from "@/lib/money";

describe("caps in euros", () => {
  it("shows the default caps as the euros they were set as", () => {
    expect([10.8, 5.4, 54, 21.6].map((usd) => formatEur(usdToEur(usd, null), "en"))).toEqual(["€10", "€5", "€50", "€20"]);
  });
  it("typing the shown bound back stays within it at any rate", () => {
    for (const rate of [null, 0.92, 0.8567, 0.95]) {
      for (const bound of [10.8, 5.4, 54, 21.6, 7.77]) {
        const typed = parseAmount(amountInput(usdToEur(bound, rate), "fi"))!;
        expect(eurToUsd(typed, rate, bound)).toBeLessThanOrEqual(bound);
        expect(eurToUsd(typed, rate, bound)).toBeCloseTo(bound, 1);
      }
    }
  });
  it("an amount clearly over the bound stays over, for the server to refuse", () => {
    expect(eurToUsd(11, null, 10.8)).toBeGreaterThan(10.8);
  });
});

describe("parseAmount", () => {
  it("takes a comma or a point", () => {
    expect(parseAmount(" 12,5 ")).toBe(12.5);
    expect(parseAmount("12.5")).toBe(12.5);
  });
  it.each(["", "0", "-1", "abc", "1e9", "1,2,3", "Infinity"])("refuses %j", (raw) => {
    expect(parseAmount(raw)).toBeNull();
  });
});
