import { describe, expect, it } from "vitest";
import { isAdminByClaims, isAdminEmail, isDevAdmin } from "@/lib/admin";

const env = (values: Record<string, string>) => values as unknown as NodeJS.ProcessEnv;

describe("isDevAdmin", () => {
  it("the person at a local checkout is its admin", () => {
    expect(isDevAdmin("dev@gaik.local", env({ NODE_ENV: "development" }))).toBe(true);
  });
  it("a deployed dev login has only the admins it names", () => {
    expect(isDevAdmin("dev@gaik.local", env({ NODE_ENV: "production" }))).toBe(false);
    const named = env({ NODE_ENV: "production", WIZARD_ADMIN_EMAILS: "anna@x.fi, Dev@gaik.local" });
    expect(isDevAdmin("dev@gaik.local", named)).toBe(true);
    expect(isDevAdmin("dev2@gaik.local", named)).toBe(false);
  });
  it("an empty list means nobody, also locally", () => {
    expect(isDevAdmin("dev@gaik.local", env({ NODE_ENV: "development", WIZARD_ADMIN_EMAILS: "" }))).toBe(false);
  });
});

describe("isAdminEmail", () => {
  it("is nobody while no list is set", () => {
    expect(isAdminEmail("a@b.fi", env({}))).toBe(false);
    expect(isAdminEmail("", env({ WIZARD_ADMIN_EMAILS: "," }))).toBe(false);
  });
});

describe("isAdminByClaims", () => {
  it("reads the group, with or without its leading slash", () => {
    expect(isAdminByClaims({ groups: ["wizard-user", "/wizard-admin"] }, env({}))).toBe(true);
    expect(isAdminByClaims({ groups: ["wizard-user"] }, env({}))).toBe(false);
  });
  it("reads the claim and the value the deployment names", () => {
    const set = env({ WIZARD_OIDC_ADMIN_CLAIM: "realm_access.roles", WIZARD_OIDC_ADMIN: "boss" });
    expect(isAdminByClaims({ realm_access: { roles: ["boss"] }, groups: ["wizard-admin"] }, set)).toBe(true);
    expect(isAdminByClaims({ groups: ["boss"] }, set)).toBe(false);
  });
  it("anything but a list of strings names no admin", () => {
    for (const groups of ["wizard-admin", { 0: "wizard-admin" }, [["wizard-admin"]], null, undefined]) {
      expect(isAdminByClaims({ groups }, env({}))).toBe(false);
    }
  });
});
