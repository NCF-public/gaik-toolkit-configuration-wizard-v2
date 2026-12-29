import { describe, expect, it } from "vitest";
import {
  languageNames,
  parseLanguages,
  transcriptionBlocks,
  transcriptionNotes,
  type TranscriptionService,
  type TranscriptionView,
} from "./transcription";
import { TRANSCRIPTION_STRINGS } from "./transcription-strings";

const s = TRANSCRIPTION_STRINGS.en;
const own: TranscriptionService = { id: "a1", name: "Whisper", processed: "own", languages: ["fi"], reason: null };
const cloud: TranscriptionService = { id: "cloud", name: null, processed: "external", languages: [], reason: null };
const view = (services: TranscriptionService[], chosen: string | null, more = {}): TranscriptionView => ({
  transcribes: true,
  services,
  chosen,
  language: "fi",
  text_may_leave: true,
  ...more,
});
const texts = (v: TranscriptionView) => transcriptionNotes(v, s).map((n) => n.text);

describe("what the PoC tab says of transcription", () => {
  it("an own server: the recording stays, the text may not", () => {
    expect(texts(view([own, cloud], "a1"))).toEqual([s.own, s.textLater]);
    expect(texts(view([own, cloud], "a1", { text_may_leave: false }))).toEqual([s.own]);
  });
  it("the cloud beside an own server warns, without sending the user to the admin", () => {
    expect(texts(view([own, cloud], "cloud"))).toEqual([s.external]);
  });
  it("one service only: ask the admin for another", () => {
    expect(texts(view([own], "a1"))).toContain(s.onlyOne);
  });
  it("external services only: ask the admin before going on", () => {
    expect(texts(view([cloud], "cloud"))).toEqual([s.external, s.onlyExternal]);
  });
  it("a service the solution cannot use does not count", () => {
    expect(texts(view([own, { ...cloud, reason: "external_forbidden" }], "a1"))).toContain(s.onlyOne);
  });
  it("no service, or a chosen one that is gone, stops the run", () => {
    expect(texts(view([], null))).toEqual([s.notSetUp]);
    expect(texts(view([cloud], null, { choice_gone: true }))).toEqual([s.chooseAgain]);
    const wav = ["call.wav"];
    expect(transcriptionBlocks(view([cloud], null), wav)).toBe(true);
    expect(transcriptionBlocks(view([cloud], null), ["report.PDF"])).toBe(false);
    expect(transcriptionBlocks(view([cloud], "cloud"), wav)).toBe(false);
    expect(transcriptionBlocks({ transcribes: false, services: [], chosen: null, language: null }, wav)).toBe(false);
    expect(transcriptionBlocks(null, wav)).toBe(false);
    const nested = { recording_in_folder: true };
    expect(transcriptionBlocks(view([cloud], null, nested), ["bundle.json"])).toBe(true);
    expect(transcriptionBlocks(view([cloud], "cloud", nested), ["bundle.json"])).toBe(false);
  });
  it("an own server the package was not made for: ask the wizard, not the admin", () => {
    const made = { ...own, reason: "package" };
    expect(texts(view([made], null))).toEqual([s.packageFirst]);
    expect(texts(view([made, cloud], "cloud"))).toEqual([s.external, s.packageFirst]);
  });
});

describe("the texts", () => {
  it("both languages have every code's text", () => {
    const { fi, en } = TRANSCRIPTION_STRINGS;
    for (const group of ["tests", "errors", "reasons"] as const) {
      expect(Object.keys(fi[group])).toEqual(Object.keys(en[group]));
    }
  });
});

describe("languages", () => {
  it("are shown by name and typed as codes", () => {
    expect(languageNames(["fi", "en"], "en")).toBe("Finnish, English");
    expect(parseLanguages(" FI, en;fi ")).toEqual(["fi", "en"]);
    expect(parseLanguages("")).toEqual([]);
    expect(parseLanguages("suomi")).toBeNull();
  });
});
