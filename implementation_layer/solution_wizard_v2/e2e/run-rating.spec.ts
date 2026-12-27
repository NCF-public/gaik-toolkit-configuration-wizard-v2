import { test, expect, type Page } from "@playwright/test";
import { loginAsDev } from "./helpers/auth";
import { setMockSessionStep } from "./helpers/dev-step";
import { resetMockSessions } from "./helpers/mock";

/**
 * Rating a test run (M4): at the top of the run's result a thumb up and a thumb
 * down; a click saves the thumb and opens an optional comment box with Send and
 * Close, the thumb stays marked, after a reload too, the other thumb changes it
 * and a click on the marked one takes it back. Only in a
 * session whose user allowed storing. The mock store has no runs and keeps no
 * ratings, so the session's latest run (run-1, ended and succeeded) and the
 * rating API are answered here; wizard_api's cleaning of the comment is played
 * by the fake.
 */

// One in-memory mock store for every worker: a reset in another of these tests
// would take the storing answer from under this one. They run in order.
test.describe.configure({ mode: "default" });

const SESSION = "ses_laskut";
const API = `**/api/sessions/${SESSION}`;

const sse = (events: object[]) => events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");

type Kept = { run_id: string; rating: string; comment: string | null; blueprint_version: number; rated_at: string };

/** The session's latest run, run-1, has ended and succeeded; ratings are kept per run, as the api keeps them. */
async function fakeRunAndRatings(page: Page) {
  const ratings = new Map<string, Kept>();
  const sent: ({ rating: string; comment: string | null } | { removed: string })[] = [];
  await page.route(`${API}/poc/files`, (route) =>
    route.fulfill({
      json: { generated: true, ready: true, problems: [], files: ["run_poc.py"], version: "v1", recordedRun: "run-1" },
    }),
  );
  await page.route(`${API}/poc/input`, (route) =>
    route.fulfill({ json: { files: [{ name: "invoice_001.pdf", bytes: 184320 }] } }),
  );
  await page.route(`${API}/poc/check`, (route) => route.fulfill({ json: { run_id: "check-1" } }));
  await page.route(`${API}/runs/check-*/stream`, (route) =>
    route.fulfill({ contentType: "text/event-stream", body: sse([{ done: true, phase: "succeeded" }]) }),
  );
  await page.route(`${API}/runs`, (route) =>
    route.request().method() === "POST" ? route.fulfill({ json: { run_id: "run-1" } }) : route.continue(),
  );
  await page.route(`${API}/runs/run-1`, (route) =>
    route.fulfill({
      json: { run_id: "run-1", phase: "succeeded", exit_code: 0, message: null, reason: null, finished: true },
    }),
  );
  await page.route(`${API}/runs/run-1/stream`, (route) =>
    route.fulfill({
      contentType: "text/event-stream",
      body: sse([{ log: "Wrote output/result.json" }, { done: true, phase: "succeeded" }]),
    }),
  );
  await page.route(`${API}/runs/run-1/output`, (route) =>
    route.fulfill({
      json: {
        runId: "run-1",
        record: { supplier: "Lyreco Finland Oy", total_amount: "412.90 EUR" },
        validation: { passed: true },
        files: [],
        downloads: [],
        skipped: [],
      },
    }),
  );
  await page.route(`${API}/ratings`, (route) => route.fulfill({ json: [...ratings.values()] }));
  await page.route(`${API}/runs/*/rating`, async (route) => {
    const runId = route.request().url().split("/runs/")[1].split("/")[0];
    if (route.request().method() === "DELETE") {
      sent.push({ removed: runId });
      ratings.delete(runId);
      return route.fulfill({ status: 204 });
    }
    const body = route.request().postDataJSON() as { rating: string; comment: string | null };
    sent.push(body);
    // As wizard_api cleans it: phone numbers and e-mail addresses replaced by a marker.
    const comment = body.comment?.replace(/\S+@\S+/g, "[poistettu]").replace(/\+?\d[\d ]{6,}\d/g, "[poistettu]") ?? null;
    const kept = { run_id: runId, rating: body.rating, comment, blueprint_version: 2, rated_at: "2026-12-17T10:00:00Z" };
    ratings.set(runId, kept);
    return route.fulfill({ status: 201, json: kept });
  });
  return { sent };
}

/** ses_laskut at Gate 3 with run-1 as its latest run, and the user's answer to storing. */
async function openSession(
  page: Page,
  baseURL: string,
  answer: "stored" | "not_stored",
) {
  await setMockSessionStep(page.request, baseURL, SESSION, 11, undefined, { latestRun: "run-1" });
  const fake = await fakeRunAndRatings(page);
  await loginAsDev(page);
  const res = await page.request.post(`/api/sessions/${SESSION}/recording`, { data: { answer } });
  expect(res.ok()).toBe(true);
  await page.goto(`/sessions/${SESSION}?tab=poc`);
  await expect(page.getByTestId("poc-run-output")).toBeVisible({ timeout: 20_000 });
  return fake;
}

const thumb = (page: Page, name: "Hyvä tulos" | "Huono tulos") =>
  page.getByTestId("run-rating").getByRole("button", { name });

/** Send or Close of the rating, not the chat's own send button. */
const ratingButton = (page: Page, name: "Lähetä" | "Sulje") =>
  page.getByTestId("run-rating").getByRole("button", { name, exact: true });

/** Nothing reaches past the right edge of the page. */
async function expectNoSideScroll(page: Page) {
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(0);
}

for (const { name, width, height } of [
  { name: "on a desktop", width: 1440, height: 900 },
  { name: "at phone width", width: 375, height: 812 },
]) {
  test.describe(`rating a test run ${name}`, () => {
    test.use({ viewport: { width, height } });

    test.beforeEach(async ({ request }) => {
      await resetMockSessions(request);
    });

    test("a thumb is saved by its click and opens the comment box; Send adds the comment, and the rating stays marked after a reload", async ({
      page,
      baseURL,
    }) => {
      const fake = await openSession(page, baseURL as string, "stored");
      const rating = page.getByTestId("run-rating");
      await expect(rating).toContainText("Oliko tulos hyödyllinen?");
      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "false");
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "false");
      await expect(page.getByTestId("run-rating-comment")).toHaveCount(0);

      // From the keyboard: the thumb takes focus and Enter presses it, which saves it.
      await thumb(page, "Huono tulos").focus();
      await page.keyboard.press("Enter");
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "true");
      await expect.poll(() => fake.sent).toEqual([{ rating: "down", comment: null }]);
      const comment = page.getByRole("textbox", { name: "Kommentti (vapaaehtoinen)" });
      await expect(comment).toBeFocused();
      await expect(rating).toContainText("Puhelinnumerot ja sähköpostiosoitteet poistetaan kommentista.");
      await expect(page.getByTestId("run-rating-counter")).toHaveText("0/1000");
      await expectNoSideScroll(page);

      const typed = "Summa väärin, soita 040 123 4567 tai maija@example.com";
      await comment.fill(typed);
      await expect(page.getByTestId("run-rating-counter")).toHaveText(`${typed.length}/1000`);
      await ratingButton(page, "Lähetä").click();

      await expect(page.getByTestId("run-rating-thanks")).toContainText("Kiitos palautteesta.");
      await expect(page.getByTestId("run-rating-comment")).toHaveCount(0);
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "true");
      expect(fake.sent.at(-1)).toEqual({ rating: "down", comment: typed });
      await expectNoSideScroll(page);

      // After a reload the saved thumb is marked again, and its comment can be edited.
      await page.reload();
      await expect(page.getByTestId("poc-run-output")).toBeVisible({ timeout: 20_000 });
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "true");
      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "false");
      await page.getByRole("button", { name: "Muokkaa kommenttia" }).click();
      await expect(page.getByTestId("run-rating-comment")).toHaveValue("Summa väärin, soita [poistettu] tai [poistettu]");
    });

    test("the other thumb changes the rating and keeps its comment; Escape closes the box; the marked thumb takes it back", async ({
      page,
      baseURL,
    }) => {
      const fake = await openSession(page, baseURL as string, "stored");
      await thumb(page, "Huono tulos").click();
      await page.getByTestId("run-rating-comment").fill("Väärä summa");
      await ratingButton(page, "Lähetä").click();
      await expect(page.getByTestId("run-rating-thanks")).toBeVisible();

      // The other thumb is saved at once, with the comment the rating had.
      await thumb(page, "Hyvä tulos").click();
      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "true");
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "false");
      await expect.poll(() => fake.sent.at(-1)).toEqual({ rating: "up", comment: "Väärä summa" });
      await expect(page.getByTestId("run-rating-comment")).toHaveValue("Väärä summa");

      // Escape closes the box and sends nothing more; Close does the same.
      const before = fake.sent.length;
      await page.keyboard.press("Escape");
      await expect(page.getByTestId("run-rating-comment")).toHaveCount(0);
      await page.getByRole("button", { name: "Muokkaa kommenttia" }).click();
      await ratingButton(page, "Sulje").click();
      await expect(page.getByTestId("run-rating-comment")).toHaveCount(0);
      expect(fake.sent.length).toBe(before);
      await expect(page.getByTestId("run-rating-thanks")).toContainText(
        "Voit poistaa arvion painamalla peukaloa uudelleen.",
      );

      // A click on the marked thumb takes the rating back, also after a reload.
      await thumb(page, "Hyvä tulos").click();
      await expect(page.getByTestId("run-rating-removed")).toHaveText("Arvio poistettu.");
      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "false");
      expect(fake.sent.at(-1)).toEqual({ removed: "run-1" });
      await page.reload();
      await expect(page.getByTestId("poc-run-output")).toBeVisible({ timeout: 20_000 });
      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "false");
      await expect(thumb(page, "Huono tulos")).toHaveAttribute("aria-pressed", "false");
      await expectNoSideScroll(page);
    });

    test("the thumbs stand above the result, seen without scrolling it", async ({ page, baseURL }) => {
      await openSession(page, baseURL as string, "stored");
      const thumbs = await page.getByTestId("run-rating").boundingBox();
      const record = await page.getByTestId("poc-run-output").getByText("Lyreco Finland Oy").boundingBox();
      expect(thumbs && record && thumbs.y < record.y).toBe(true);
    });

    test("a thumb whose saving failed is not shown as given once the box is closed", async ({ page, baseURL }) => {
      await openSession(page, baseURL as string, "stored");
      // The last route added answers first: every rating is refused as too many.
      await page.route(`${API}/runs/*/rating`, (route) =>
        route.fulfill({ status: 429, json: { error: "rate_limited" } }),
      );
      await thumb(page, "Hyvä tulos").click();
      await expect(page.getByTestId("run-rating-error")).toHaveText(
        "Liian monta arviota lyhyessä ajassa. Yritä hetken päästä uudelleen.",
      );

      await ratingButton(page, "Sulje").click();

      await expect(thumb(page, "Hyvä tulos")).toHaveAttribute("aria-pressed", "false");
      await expect(page.getByTestId("run-rating-thanks")).toHaveCount(0);
    });

    test("a comment over 1000 characters is not sent", async ({ page, baseURL }) => {
      const fake = await openSession(page, baseURL as string, "stored");
      await thumb(page, "Hyvä tulos").click();
      await page.getByTestId("run-rating-comment").fill("a".repeat(1001));

      await expect(page.getByTestId("run-rating-counter")).toHaveText("1001/1000");
      await expect(ratingButton(page, "Lähetä")).toBeDisabled();
      await expectNoSideScroll(page);
      // The thumb alone went, on its click.
      expect(fake.sent).toEqual([{ rating: "up", comment: null }]);
    });
  });
}

test.describe("rating a test run where the user said not to store", () => {
  test.beforeEach(async ({ request }) => {
    await resetMockSessions(request);
  });

  test("shows no thumbs and asks the api for no ratings", async ({ page, baseURL }) => {
    let asked = 0;
    page.on("request", (req) => {
      if (/\/ratings$|\/rating$/.test(req.url())) asked += 1;
    });
    await openSession(page, baseURL as string, "not_stored");

    await expect(page.getByTestId("poc-run-output")).toBeVisible();
    await expect(page.getByTestId("run-rating")).toHaveCount(0);
    expect(asked).toBe(0);
  });
});
