import { describe, expect, it } from "vitest";
import { ARCHITECTURE, architectureParts, BOX, LINKS, PLACE, VIEW, type PartId } from "./architecture";
import type { ApiSecurityState } from "./wizard-api-client";

const LOCALES = ["fi", "en"] as const;
const FULL: ApiSecurityState = {
  agent: "pod",
  agent_network: "listed",
  malware_scan: true,
  content_check: true,
  data_encrypted: true,
  user_token: true,
  test_runs: "own_key",
  monitoring: true,
  monitoring_text: false,
};
const BARE: ApiSecurityState = {
  agent: "api",
  agent_network: "shared",
  malware_scan: false,
  content_check: false,
  data_encrypted: false,
  user_token: false,
  test_runs: "off",
  monitoring: false,
  monitoring_text: false,
};
const tones = (state: ApiSecurityState | undefined, signIn: "proxy" | "dev") =>
  architectureParts("en", signIn, state).flatMap((part) => part.states.map((s) => s.tone));
const onEdge = (id: PartId, [x, y]: readonly number[]) => {
  const [left, top] = PLACE[id];
  const [right, bottom] = [left + BOX.width, top + BOX.height];
  return x >= left && x <= right && y >= top && y <= bottom && (x === left || x === right || y === top || y === bottom);
};

describe("the installation's architecture", () => {
  it("shows every protection on where all are set, and none on where none is", () => {
    expect(new Set(tones(FULL, "proxy"))).toEqual(new Set(["ok"]));
    expect(tones(BARE, "dev")).not.toContain("ok");
  });

  it("says nothing of what the api does not tell", () => {
    const { agent, agent_network, malware_scan, data_encrypted } = FULL;
    const older = architectureParts("en", "proxy", { agent, agent_network, malware_scan, data_encrypted });
    const states = Object.fromEntries(older.map((part) => [part.id, part.states.length]));
    expect(states).toMatchObject({ agent: 1, storage: 1, checks: 1, api: 0, test: 0, monitoring: 0 });
    expect(architectureParts("en", "proxy", undefined).flatMap((part) => part.states)).toHaveLength(1);
  });

  it("draws each arrow from the edge of one part to the edge of another", () => {
    for (const { from, to, points } of Object.values(LINKS)) {
      expect(onEdge(from, points[0])).toBe(true);
      expect(onEdge(to, points.at(-1)!)).toBe(true);
    }
    for (const [x, y] of Object.values(PLACE)) {
      expect(x + BOX.width).toBeLessThanOrEqual(VIEW.width);
      expect(y + BOX.height).toBeLessThanOrEqual(VIEW.height);
    }
  });

  it("follows the same arrows in both languages, and every arrow once at least", () => {
    const steps = LOCALES.map((l) => ARCHITECTURE[l].flows.map((f) => f.steps.map((s) => s.link)));
    expect(steps[0]).toEqual(steps[1]);
    expect(new Set(steps[0].flat())).toEqual(new Set(Object.keys(LINKS)));
  });

  it.each(LOCALES)("names no hosting platform, address or environment (%s)", (locale) => {
    expect(JSON.stringify(ARCHITECTURE[locale])).not.toMatch(
      /rahti|openshift|\bcsc\b|https?:\/\/|\bs4\b|staging|namespace|localhost/i,
    );
  });
});
