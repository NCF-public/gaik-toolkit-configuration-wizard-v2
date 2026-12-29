import { expect, test, type APIRequestContext, type Browser, type Page } from "@playwright/test";
import { DEV_USERS, loginAsDev, type DevUser } from "./helpers/auth";
import { ownerId } from "../lib/owner-id";
import { getWizardApiUrl as apiBase } from "./helpers/api";
import { draft } from "./helpers/bpmn-stack";

const STACK_E2E = process.env.PLAYWRIGHT_STACK_E2E === "true";
const AFTER_ACTION = { timeout: 20_000 };

/**
 * Usage tiers, the admin's settings and a second person's approval, with
 * wizard_api and Postgres behind them. The web app must run with
 * WIZARD_ADMIN_EMAILS=dev@gaik.local: dev is the admin, dev2 a user.
 */

const ownerOf = (user: DevUser) => ownerId(user.email);

const as = (user: DevUser, admin = false) => ({
  "X-Wizard-User-Id": ownerOf(user),
  ...(admin ? { "X-Wizard-User-Admin": "1" } : {}),
});

async function settings(request: APIRequestContext, values: Record<string, unknown>) {
  const res = await request.put(`${apiBase()}/admin/settings`, { headers: as(DEV_USERS.primary, true), data: { values } });
  expect(res.ok(), await res.text()).toBe(true);
}

async function change(request: APIRequestContext, user: DevUser, data: Record<string, unknown>) {
  const url = `${apiBase()}/admin/users/${ownerOf(user)}`;
  const res = await request.patch(url, { headers: as(DEV_USERS.primary, true), data });
  expect(res.ok(), await res.text()).toBe(true);
}

/** The settings these tests change, back at the installation's own. */
const DEFAULTS = {
  gate_approval: null,
  live_agents_per_user: null,
  cap_reset: null,
  cap_reset_weekday: null,
  cap_reset_day: null,
};

/** A session of `user` that stands on Gate 1. */
async function atGate1(request: APIRequestContext, user: DevUser, title: string): Promise<string> {
  const made = await request.post(`${apiBase()}/sessions`, { headers: as(user), data: { user_id: ownerOf(user), title } });
  const id = ((await made.json()) as { id: string }).id;
  const moved = await request.patch(`${apiBase()}/sessions/${id}`, { headers: as(user), data: { step: 4 } });
  expect(moved.ok(), await moved.text()).toBe(true);
  // What Gate 1 reviews, as the agent would have written it.
  const blueprint = draft();
  const written = await request.post(`${apiBase()}/test/sessions/${id}/draft`, {
    headers: as(user),
    data: {
      ...blueprint,
      business_spec: { ...blueprint.business_spec, expected_value: ["Less typing"] },
    },
  });
  expect(written.status(), await written.text()).toBe(204);
  return id;
}

async function signedIn(browser: Browser, user: DevUser): Promise<Page> {
  const page = await (await browser.newContext()).newPage();
  await loginAsDev(page, user);
  return page;
}

test.describe("usage tiers and approvals (stack)", () => {
  test.skip(!STACK_E2E, "set PLAYWRIGHT_STACK_E2E=true");
  test.describe.configure({ mode: "serial" });

  test.beforeEach(async ({ request, browser }) => {
    // Both have signed in once, so both are in the admin's list.
    for (const user of [DEV_USERS.primary, DEV_USERS.secondary]) await (await signedIn(browser, user)).context().close();
    await settings(request, DEFAULTS);
    await change(request, DEV_USERS.primary, { tier: "advanced", approver: false, cap_usd: null });
    await change(request, DEV_USERS.secondary, { tier: "normal", approver: false, cap_usd: null });
  });

  // The other stack specs approve their own gates.
  test.afterAll(async ({ request }) => {
    if (STACK_E2E) await settings(request, DEFAULTS);
  });

  test("the start view offers what the tier allows", async ({ browser, request }) => {
    const admin = await signedIn(browser, DEV_USERS.primary);
    await expect(admin.locator('[data-testid="user-tier"]:visible')).toHaveText("Advanced · Admin");
    await admin.getByTestId("start-model").getByRole("button").click();
    await admin.getByRole("menuitemradio", { name: "Claude Opus 5.5" }).click();
    await expect(admin.getByTestId("start-effort")).toBeVisible();
    // A model without a reasoning level takes the choice away.
    await admin.getByTestId("start-model").getByRole("button").click();
    await admin.getByRole("menuitemradio", { name: "Claude Haiku 5.5" }).click();
    await expect(admin.getByTestId("start-effort")).toHaveCount(0);

    const user = await signedIn(browser, DEV_USERS.secondary);
    await expect(user.locator('[data-testid="user-tier"]:visible')).toHaveText("Normal");
    await expect(user.getByTestId("chat-background")).toBeVisible();
    await expect(user.getByTestId("start-model")).toHaveCount(0);

    await change(request, DEV_USERS.secondary, { tier: "lite" });
    await user.reload();
    await expect(user.getByTestId("chat-pace")).toBeVisible();
    await expect(user.getByTestId("chat-background")).toHaveCount(0);
  });

  test("a user who is no admin has their own page only", async ({ browser }) => {
    const user = await signedIn(browser, DEV_USERS.secondary);
    await user.goto("/settings");
    await expect(user.getByTestId("my-tier")).toHaveText("Normal");
    await expect(user.getByRole("navigation", { name: "Asetukset" })).toHaveCount(0);
    for (const path of ["organisation", "users", "usage"]) {
      await user.goto(`/settings/${path}`);
      await expect(user.getByTestId("organisation-form").or(user.getByTestId("invite-user")).or(user.getByTestId("usage-users"))).toHaveCount(0);
      await expect(user.getByRole("main")).not.toContainText(DEV_USERS.primary.email);
    }
  });

  test("an admin changes the organisation's settings and a user's tier", async ({ browser }) => {
    const admin = await signedIn(browser, DEV_USERS.primary);
    await admin.goto("/settings/organisation");
    // Its environment variable, 2 by default, is the most an admin may set.
    const agents = admin.getByLabel("Käynnissä olevia wizardeja");
    await expect(agents).toHaveValue("2");
    await agents.fill("3");
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect(admin.getByTestId("settings-error").first()).toContainText("ylärajan, joka on 2", AFTER_ACTION);
    await agents.fill("1");
    await admin.getByLabel("Kuka hyväksyy gaten").selectOption("second");
    await expect(admin.getByTestId("few-approvers")).toBeVisible();
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect(admin.getByTestId("settings-error")).toHaveCount(0, AFTER_ACTION);
    // A refused save leaves the form as it was: the choice is still what is shown and sent.
    await agents.fill("3");
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect(admin.getByTestId("settings-error").first()).toBeVisible(AFTER_ACTION);
    await expect(agents).toHaveValue("3");
    await expect(admin.getByLabel("Kuka hyväksyy gaten")).toHaveValue("second");
    await agents.fill("1");
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect(admin.getByTestId("settings-error")).toHaveCount(0, AFTER_ACTION);
    await admin.reload();
    await expect(agents).toHaveValue("1");
    await expect(admin.getByLabel("Kuka hyväksyy gaten")).toHaveValue("second");

    await admin.goto("/settings/users");
    const row = admin.getByTestId("user-row").filter({ hasText: DEV_USERS.secondary.email });
    await row.getByLabel("Käyttötaso").selectOption("lite");
    await row.getByLabel("Hyväksyjä").check();
    await row.getByRole("button", { name: "Tallenna" }).click();
    const user = await signedIn(browser, DEV_USERS.secondary);
    await expect
      .poll(async () => {
        await user.reload();
        return user.locator('[data-testid="user-tier"]:visible').textContent();
      }, AFTER_ACTION)
      .toBe("Lite · Hyväksyjä");
  });

  test("an admin sees the installation's protections and cannot change them", async ({ browser }) => {
    const admin = await signedIn(browser, DEV_USERS.primary);
    await admin.goto("/settings/organisation");
    const security = admin.getByTestId("security-settings");
    for (const id of ["agent", "agent_network", "malware_scan", "data_encrypted"]) {
      const row = security.getByTestId(`protection-${id}`);
      await expect(row).toBeVisible();
      await expect(row.locator("input, select, button")).toHaveCount(0);
    }
  });

  test("an admin reads the documentation, which a user does not see", async ({ browser }) => {
    const admin = await signedIn(browser, DEV_USERS.primary);
    await admin.goto("/settings");
    await admin.getByRole("link", { name: "Dokumentaatio" }).click();
    const doc = admin.getByTestId("admin-doc");
    await expect(doc.getByRole("heading", { name: "Arkkitehtuuri" })).toBeVisible(AFTER_ACTION);
    const step = doc.getByTestId("architecture-step");
    const first = await step.textContent();
    await doc.getByRole("button", { name: "Seuraava vaihe" }).click();
    await expect(step).not.toHaveText(first!);
    await doc.getByTestId("part-agent").click();
    await expect(doc.getByTestId("architecture-part")).toContainText("WIZARD_AGENT_IMAGE");
    await expect(doc.getByTestId("part-signin")).toHaveAttribute("data-tone", "warn");
    for (const name of ["Tietoturva", "AIOps-valvonta"]) {
      await admin.getByRole("navigation", { name: "Valitse dokumentti" }).getByRole("link", { name }).click();
      await expect(doc.getByRole("heading", { name, level: 3 })).toBeVisible(AFTER_ACTION);
    }

    const user = await signedIn(browser, DEV_USERS.secondary);
    await user.goto("/settings/documentation");
    await expect(user.getByTestId("admin-doc")).toHaveCount(0);
    await user.goto("/settings");
    await expect(user.getByRole("link", { name: "Dokumentaatio" })).toHaveCount(0);
  });

  test("an admin sets how often the users' usage resets and on which day", async ({ browser, request }) => {
    const admin = await signedIn(browser, DEV_USERS.primary);
    const stored = async () => {
      const res = await request.get(`${apiBase()}/admin/settings`, { headers: as(DEV_USERS.primary, true) });
      const { settings: all } = (await res.json()) as { settings: Array<{ name: string; value: unknown }> };
      return all.find((x) => x.name === "cap_reset")?.value;
    };
    await admin.goto("/settings/organisation");
    const every = admin.getByLabel("Käyttäjien käyttö nollautuu");
    await expect(every).toHaveValue("monthly");
    await expect(admin.getByLabel("Nollauspäivä kuukaudessa")).toHaveValue("1");
    await every.selectOption("weekly");
    await expect(admin.getByLabel("Nollauspäivä kuukaudessa")).toHaveCount(0);
    await admin.getByLabel("Nollauspäivä", { exact: true }).selectOption({ label: "keskiviikko" });
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect.poll(stored, AFTER_ACTION).toBe("weekly");
    await admin.reload();
    await expect(every).toHaveValue("weekly");
    await expect(admin.getByLabel("Nollauspäivä", { exact: true })).toHaveValue("3");

    const user = await signedIn(browser, DEV_USERS.secondary);
    await user.goto("/settings");
    await expect(user.getByTestId("my-usage")).toContainText(/nollautuu \d+\.\d+\.\d{4}/);

    await every.selectOption("never");
    await admin.getByRole("button", { name: "Tallenna", exact: true }).click();
    await expect.poll(stored, AFTER_ACTION).toBe("never");
    await admin.goto("/settings/usage");
    await expect(admin.getByTestId("usage-users")).toContainText("ei nollaudu");
  });

  test("a second person reads the waiting session and approves its gate", async ({ browser, request }) => {
    await settings(request, { gate_approval: "second" });
    await change(request, DEV_USERS.secondary, { approver: true });
    const title = `Tilausten poiminta ${Date.now()}`;
    const id = await atGate1(request, DEV_USERS.primary, title);

    const maker = await signedIn(browser, DEV_USERS.primary);
    const approver = await signedIn(browser, DEV_USERS.secondary);
    await approver.goto(`/approvals/${id}`);
    await expect(approver.getByText("Sessio ei enää odota hyväksyntääsi.")).toBeVisible();

    await maker.goto(`/sessions/${id}`);
    await expect(maker.getByRole("button", { name: "Hyväksy vaatimukset" })).toHaveCount(0);
    await maker.getByRole("button", { name: "Lähetä hyväksyttäväksi" }).click();
    await expect(maker.getByTestId("approval-sent")).toBeVisible(AFTER_ACTION);

    await approver.goto("/");
    await approver.getByTestId("approvals-link").first().click();
    await approver.getByTestId("waiting-approvals").getByRole("link", { name: title }).click();
    await expect(approver.getByRole("heading", { level: 1 })).toHaveText(title);
    await expect(approver.getByText("Less typing")).toBeVisible();
    // The session's own page stays the maker's.
    const own = await approver.request.get(`/sessions/${id}`);
    expect(await own.text()).not.toContain(title);
    await approver.getByRole("button", { name: "Hyväksy vaatimukset" }).click();
    await approver.waitForURL("**/approvals", AFTER_ACTION);
    await expect(approver.getByRole("link", { name: title })).toHaveCount(0);

    await maker.reload();
    await maker.getByTestId("approval-history").getByText("Hyväksynnät").click();
    await expect(maker.getByTestId("approval-history")).toContainText(`hyväksytty: ${DEV_USERS.secondary.email}`);
  });

  test("an admin alone approves their own gate with a written reason", async ({ browser, request }) => {
    await settings(request, { gate_approval: "second" });
    const id = await atGate1(request, DEV_USERS.primary, `Oma sessio ${Date.now()}`);
    const admin = await signedIn(browser, DEV_USERS.primary);
    await admin.goto(`/sessions/${id}`);
    const form = admin.getByTestId("override-own");
    await form.getByLabel(/Perustelu/).fill("ok");
    await form.getByRole("button", { name: "Hyväksy ohituksella" }).click();
    await expect(form.getByRole("alert")).toContainText("vähintään 5 merkkiä", AFTER_ACTION);
    await form.getByLabel(/Perustelu/).fill("Ei toista hyväksyjää vielä");
    await form.getByRole("button", { name: "Hyväksy ohituksella" }).click();
    await expect(form).toHaveCount(0, AFTER_ACTION);
    const detail = await (await request.get(`${apiBase()}/sessions/${id}`, { headers: as(DEV_USERS.primary) })).json();
    expect(detail.gate_statuses.gate_1).toBe("approved");
    expect(detail.approval.history.at(-1)).toMatchObject({ action: "overridden", reason: "Ei toista hyväksyjää vielä" });
  });
});
