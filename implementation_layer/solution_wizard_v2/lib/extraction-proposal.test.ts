import { describe, expect, it } from "vitest";
import type { FieldSpec } from "@/components/field-schema-editor";
import {
  buildReadableFields,
  cleanTechnicalWording,
  extractExample,
  extractionProposalHeading,
  extractionProposalStatus,
  missingPolicyText,
} from "@/lib/extraction-proposal";

const fiLabels = {
  heading: "Mitä tietoja poimitaan?",
  headingTicket: "Mitä tietoja tikettiin poimitaan?",
  leftEmpty: "Jätetään tyhjäksi, jos tietoa ei mainita",
  defaultValue: "Oletusarvo: {value}",
  noDefault: "Ei oletusta",
};

describe("extractionProposalHeading", () => {
  it("uses the ticket heading when the solution produces tickets", () => {
    expect(extractionProposalHeading(fiLabels, "MaintenanceTicket", "Huoltotiketti ääniviestistä")).toBe(
      "Mitä tietoja tikettiin poimitaan?",
    );
    expect(extractionProposalHeading(fiLabels, "InvoiceFields", "Laskujen poiminta")).toBe(
      "Mitä tietoja poimitaan?",
    );
  });
});

describe("extractionProposalStatus", () => {
  it("marks an ungenerated prompt proposal after Gate 1 as awaiting approval", () => {
    expect(
      extractionProposalStatus({
        wizardStep: 5,
        gate1Approved: true,
        fieldCount: 4,
        proposal: { promptMarkdown: "## Fields", schemaGenerated: false },
      }),
    ).toBe("awaiting_approval");
  });

  it("marks a generated schema as approved", () => {
    expect(
      extractionProposalStatus({
        wizardStep: 5,
        gate1Approved: true,
        fieldCount: 4,
        proposal: { promptMarkdown: "## Fields", schemaGenerated: true, schemaCode: "class Ticket: ..." },
      }),
    ).toBe("approved");
  });

  it("waits until extraction_requirements.md is written before offering approval on step 5", () => {
    expect(
      extractionProposalStatus({
        wizardStep: 5,
        gate1Approved: true,
        fieldCount: 3,
        proposal: null,
      }),
    ).toBe("none");
  });

  it("never offers the guide for approval again once Gate 2 or a later gate is approved (#325)", () => {
    // A finished package whose prompt is a moment newer than its schema reads as
    // not generated; approving the guide then would reopen Gates 3 and 4.
    expect(
      extractionProposalStatus({
        wizardStep: 12,
        gate1Approved: true,
        gate2Approved: true,
        fieldCount: 4,
        proposal: { promptMarkdown: "## Fields", schemaGenerated: false },
      }),
    ).toBe("approved");
  });

  it("stays none before Gate 1 is approved", () => {
    expect(
      extractionProposalStatus({
        wizardStep: 4,
        gate1Approved: false,
        fieldCount: 3,
        proposal: { promptMarkdown: "## Fields", schemaGenerated: false },
      }),
    ).toBe("none");
  });
});

describe("extractExample & cleanTechnicalWording", () => {
  it("separates parenthesised Finnish and English examples from descriptions", () => {
    expect(extractExample("Vikaantuneen laitteen nimi tai tunnus (esim. Pumppu-04, IV-kone 2).")).toEqual({
      cleaned: "Vikaantuneen laitteen nimi tai tunnus.",
      example: "Pumppu-04, IV-kone 2",
    });
    expect(extractExample("Site location (e.g., Building B, 2nd floor)")).toEqual({
      cleaned: "Site location",
      example: "Building B, 2nd floor",
    });
  });

  it("replaces raw null and leave_empty wording", () => {
    const cleaned = cleanTechnicalWording("Jos ei mainita, palauta `null`.", fiLabels.leftEmpty);
    expect(cleaned).not.toContain("null");
    expect(cleaned).toContain("jätetään tyhjäksi");
  });
});

describe("buildReadableFields", () => {
  it("reads human labels and examples from extraction_requirements.md and avoids null jargon", () => {
    const fields: FieldSpec[] = [
      {
        name: "equipment_id",
        type: "text",
        required: true,
        missingBehavior: "empty",
        rule: "Laitteen tunnus tai nimi (esim. Pumppu-04).",
      },
      {
        name: "urgency_level",
        type: "enum",
        allowedValues: ["Kriittinen", "Kiireellinen", "Normaali"],
        required: false,
        missingBehavior: "empty",
        rule: "Kiireellisyys. Jos ei mainita, palauta `null`.",
      },
    ];
    const prompt = [
      "## Kentät",
      "- **Laitteen tunnus** (`equipment_id`): Laitteen nimi tai numero.",
      "- **Kiireellisyys** (`urgency_level`): Arvioitu kiireellisyys. Esimerkki: Kiireellinen",
    ].join("\n");

    const rows = buildReadableFields(fields, null, prompt, fiLabels);
    expect(rows[0]).toMatchObject({
      key: "equipment_id",
      label: "Laitteen tunnus",
      example: "Pumppu-04",
      required: true,
      missingText: fiLabels.leftEmpty,
    });
    expect(rows[1]).toMatchObject({
      key: "urgency_level",
      label: "Kiireellisyys",
      example: "Kiireellinen",
      allowedValues: ["Kriittinen", "Kiireellinen", "Normaali"],
    });
    expect(rows[1].description).not.toContain("null");
  });

  it("never takes a type or requirement note after the field key as its label", () => {
    const fields: FieldSpec[] = [
      { name: "vendor_name", type: "text", required: true, missingBehavior: "empty", rule: "" },
      { name: "invoice_number", type: "text", required: true, missingBehavior: "empty", rule: "" },
      { name: "is_paid", type: "boolean", required: false, missingBehavior: "empty", rule: "" },
      { name: "equipment_id", type: "text", required: true, missingBehavior: "empty", rule: "" },
      { name: "supplier", type: "text", required: true, missingBehavior: "empty", rule: "" },
      { name: "due_date", type: "date", required: true, missingBehavior: "empty", rule: "" },
      { name: "buyer", type: "text", required: false, missingBehavior: "empty", rule: "" },
      { name: "site", type: "text", required: false, missingBehavior: "empty", rule: "" },
    ];
    const prompt = [
      "- **vendor_name** (text, required): Supplier name.",
      "- `invoice_number` (teksti / pakollinen): Laskun numero.",
      "- is_paid (boolean, optional): Onko maksettu.",
      "- **equipment_id** (Laitteen tunnus): Laitteen nimi.",
      "- **supplier** (Toimittajan nimi, pakollinen): Toimittaja.",
      "- **due_date** (date required): Eräpäivä.",
      "- **buyer** (text, pakollinen, esim. ACME Oy): Ostaja.",
      "- **site** (Kohde / työmaa): Missä työ tehtiin.",
    ].join("\n");
    const labels = buildReadableFields(fields, null, prompt, fiLabels).map((r) => r.label);
    const unlabelled = buildReadableFields(fields, null, "", fiLabels).map((r) => r.label);
    // A type note gives no label: the field keeps the one it has without a prompt.
    for (const i of [0, 1, 2, 5, 6]) expect(labels[i], fields[i].name).toBe(unlabelled[i]);
    expect(unlabelled[0]).not.toMatch(/text|required/i);
    expect(labels[3]).toBe("Laitteen tunnus");
    // The requirement after a label is not part of it.
    expect(labels[4]).toBe("Toimittajan nimi");
    expect(labels[7]).toBe("Kohde / työmaa");
  });

  it("keeps a label that only begins with a type word's letters", () => {
    const fields: FieldSpec[] = [
      { name: "strategy", type: "text", required: false, missingBehavior: "empty", rule: "" },
      { name: "integration", type: "text", required: false, missingBehavior: "empty", rule: "" },
      { name: "list_price", type: "number", required: false, missingBehavior: "empty", rule: "" },
      { name: "code", type: "text", required: false, missingBehavior: "empty", rule: "" },
    ];
    const prompt = [
      "- **strategy** (Strategia): Valittu strategia.",
      "- **integration** (Integraatio): Kohdejärjestelmä.",
      "- **list_price** (Listahinta): Hinta ennen alennusta.",
      "- **code** (str max 20): Tunniste.",
    ].join("\n");
    const labels = buildReadableFields(fields, null, prompt, fiLabels).map((r) => r.label);
    expect(labels.slice(0, 3)).toEqual(["Strategia", "Integraatio", "Listahinta"]);
    // A note that starts with a whole type word is still no label.
    expect(labels[3]).toBe(buildReadableFields(fields, null, "", fiLabels)[3].label);
  });

  it("takes no example and no type-first note as a label, and keeps the label before them", () => {
    const label = (note: string) =>
      buildReadableFields(
        [{ name: "field_x", type: "text", required: false, missingBehavior: "empty", rule: "" }],
        null,
        `- **field_x** ${note}: Kuvaus.`,
        fiLabels,
      )[0].label;
    const fallback = label("");
    // An example's own commas separate examples, not a label from them.
    for (const note of [
      "(esim. Pumppu-04, IV-kone 2)",
      "(e.g., Building B, 2nd floor)",
      "(example: Building B)",
      "(text, pakollinen, esim. ACME Oy, Beta Oy)",
      // A type first, then its format, unit or limit.
      "(date, YYYY-MM-DD)",
      "(str, max 20)",
      "(number, EUR)",
      "(text max 20)",
      "(teksti max 20)",
      "(enum: low / high)",
    ]) {
      expect(label(note), note).toBe(fallback);
    }
    expect(label("(Hankkeen nimi, pakollinen, esim. GAIK)")).toBe("Hankkeen nimi");
    expect(label("(Esimerkkiyritys)")).toBe("Esimerkkiyritys");
    // A word that only begins with a type word's letters, also past ASCII.
    expect(label("(Strömmen nimi)")).toBe("Strömmen nimi");
    expect(label("(Numero tilaukselle)")).toBe("Numero tilaukselle");
  });

  it("maps leave_empty policy to plain missing text", () => {
    expect(missingPolicyText({ missingBehavior: "default" }, "leave_empty", fiLabels)).toBe(fiLabels.leftEmpty);
  });
});
