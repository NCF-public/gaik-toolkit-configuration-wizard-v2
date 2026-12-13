import { describe, expect, it } from "vitest";
import { ownKeyOffered } from "./own-key-offer";

const tier = (allowed: boolean) => ({ own_key: { allowed } });

describe("ownKeyOffered", () => {
  it("offers an own key only where the user's tier has one", () => {
    expect(ownKeyOffered(tier(true), true, false)).toBe(true);
    expect(ownKeyOffered(tier(false), true, false)).toBe(false);
  });

  it("offers a key kept from before, so that it can be removed", () => {
    expect(ownKeyOffered(tier(false), true, true)).toBe(true);
  });

  it("offers nothing when wizard_api could not say what the tier gives", () => {
    expect(ownKeyOffered(null, true, false)).toBe(false);
  });

  it("offers it on local mock data, which has no tiers", () => {
    expect(ownKeyOffered(null, false, false)).toBe(true);
  });
});
