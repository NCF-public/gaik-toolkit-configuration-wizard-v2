import { expect, test, type Page } from "@playwright/test";
import { loginAsDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { hydrated } from "./helpers/session";

const draft = "Keep this invoice correction until the service returns.";
const field = (page: Page) => page.locator('textarea[name="message"]');
const reload = (page: Page) => page.getByRole("button", { name: "Lataa uudelleen", exact: true });
const refusal = {
  status: 503,
  contentType: "application/json",
  headers: { "x-wizard-maintenance": "on", "Retry-After": "60" },
  body: JSON.stringify({ maintenance: true }),
};

async function newSession(page: Page) {
  // Use the browser's fetch: a production build sets a Secure cookie even
  // on localhost, which the standalone APIRequestContext does not send on HTTP.
  const result = await page.evaluate(async () => {
    const response = await fetch("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Maintenance regression" }),
    });
    const body = await response.json();
    return { status: response.status, id: body.id as string };
  });
  expect(result.status).toBe(201);
  await page.goto(`/sessions/${result.id}`);
  await hydrated(page);
}

for (const width of [390, 1440]) {
  test.describe(`maintenance at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test("a refused public-page prefetch never reloads the privacy notice", async ({ page }) => {
      await page.route("**/*", (route) => {
        const url = new URL(route.request().url());
        if (url.searchParams.has("_rsc") && url.pathname === "/") {
          return route.fulfill(refusal);
        }
        return route.continue();
      });
      await page.goto("/privacy");
      await page.getByRole("link", { name: "Takaisin" }).scrollIntoViewIfNeeded();
      let documents = 0;
      page.on("request", (request) => { if (request.isNavigationRequest()) documents++; });
      // Also exercise the refused prefetch explicitly when run against next dev,
      // which does not prefetch links. The same spec runs against next start.
      expect(await page.evaluate(async () => (await fetch("/?_rsc=maintenance-regression")).status)).toBe(503);
      await expect(page.getByRole("heading", { name: "Tietosuojaseloste", level: 1 })).toBeVisible();
      expect(documents).toBe(0);
      await expect(reload(page)).toHaveCount(0);
    });

    test("a background refusal keeps the draft until the user chooses to reload", async ({ page, request }, testInfo) => {
      await resetMockSessions(request);
      await loginAsDev(page);
      await newSession(page);
      await field(page).fill(draft);
      await page.route("**/api/maintenance-regression", (route) => route.fulfill(refusal));
      let documents = 0;
      page.on("request", (request) => { if (request.isNavigationRequest()) documents++; });
      await page.evaluate(() => fetch("/api/maintenance-regression"));
      await expect(reload(page)).toBeVisible();
      await expect(field(page)).toHaveValue(draft);
      expect(documents).toBe(0);
      await page.screenshot({ path: testInfo.outputPath("maintenance-notice.png"), fullPage: true });
      // Once a break is detected, later polls cannot force a reload either.
      await page.evaluate(() => fetch("/api/maintenance-regression"));
      await expect(field(page)).toHaveValue(draft);
      expect(documents).toBe(0);
      await reload(page).click();
      await expect.poll(() => documents).toBeGreaterThan(0);
    });

    test("a refused Send restores the message without reloading the page", async ({ page, request }) => {
      await resetMockSessions(request);
      await loginAsDev(page);
      await newSession(page);
      await page.route("**/api/sessions/*/chat", (route) => route.fulfill(refusal));
      await field(page).fill(draft);
      let documents = 0;
      page.on("request", (request) => { if (request.isNavigationRequest()) documents++; });
      await field(page).press("Enter");
      await expect(reload(page)).toBeVisible();
      await expect(field(page)).toHaveValue(draft);
      expect(documents).toBe(0);
    });

    test("a temporarily disabled input does not allow an automatic reload", async ({ page }) => {
      await loginAsDev(page);
      await hydrated(page);
      const input = page.locator("textarea").first();
      await input.fill(draft);
      await input.evaluate((element) => { element.setAttribute("disabled", ""); });
      await page.route("**/api/maintenance-regression", (route) => route.fulfill(refusal));
      let documents = 0;
      page.on("request", (request) => { if (request.isNavigationRequest()) documents++; });
      await page.evaluate(() => fetch("/api/maintenance-regression"));
      await expect(reload(page)).toBeVisible();
      await expect(input).toHaveValue(draft);
      expect(documents).toBe(0);
    });

    test("an ordinary unavailable response does not show a maintenance notice", async ({ page }) => {
      await loginAsDev(page);
      await hydrated(page);
      await page.locator("textarea").first().fill(draft);
      await page.route("**/api/maintenance-regression", (route) => route.fulfill({
        status: 503, contentType: "application/json", body: "{}",
      }));
      await page.evaluate(() => fetch("/api/maintenance-regression"));
      await expect(reload(page)).toHaveCount(0);
      await expect(page.locator("textarea").first()).toHaveValue(draft);
    });
  });
}
