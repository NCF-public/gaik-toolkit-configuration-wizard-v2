import { test, expect, type Page } from "@playwright/test";
import { loginAsDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { setMockSessionStep } from "./helpers/dev-step";
import { selectWorkspaceTab } from "./helpers/workspace";

// A gate action is a server action: on a busy dev server it takes a few seconds.
const AFTER_ACTION = { timeout: 20_000 };

const MOVED = "Sessio oli jo edennyt toisessa ikkunassa, joten päätöstäsi ei tallennettu.";

/**
 * A gate approval made on a page the session has already left (another tab
 * decided first), and what an approval sends to the chat.
 * Each test uses its own e2e-only mock fixture (lib/mock-sessions.ts).
 */

// Answers POST /chat as wizard_api streams it, and collects what was sent.
// While `failing` is set the chat answers 500 instead.
async function fakeChat(page: Page) {
  const state = { sent: [] as string[], failing: false };
  await page.route("**/api/sessions/*/chat", (route) => {
    if (route.request().method() !== "POST") return route.continue();
    if (state.failing) return route.fulfill({ status: 500, contentType: "application/json", body: "{}" });
    state.sent.push((route.request().postDataJSON() as { message: string }).message);
    return route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: `data: ${JSON.stringify({ delta: "Selvä." })}\n\ndata: ${JSON.stringify({ done: true })}\n\n`,
    });
  });
  return state;
}

test.describe("a gate decision on a page the session has left", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ request }) => {
    await resetMockSessions(request);
  });

  test("an approval from a page left open approves nothing and says so", async ({ page, context }) => {
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto("/sessions/ses_gate2_pending");
    await expect(page.getByText("VAIHE 9 / 13")).toBeVisible();

    // Another tab approves Gate 2 and goes on to the next gate's step.
    const other = await context.newPage();
    await fakeChat(other);
    await other.goto("/sessions/ses_gate2_pending");
    await other.getByTestId("gate2-actions").getByRole("button", { name: "Hyväksy ratkaisun rakenne" }).click();
    await expect(other.getByText("VAIHE 10 / 13")).toBeVisible(AFTER_ACTION);
    await other.close();

    await page.getByTestId("gate2-actions").getByRole("button", { name: "Hyväksy ratkaisun rakenne" }).click();
    await expect(page.getByText(MOVED)).toBeVisible(AFTER_ACTION);
    await expect(page.getByText("VAIHE 10 / 13")).toBeVisible();
    await expect(page).toHaveURL(/notice=gate_moved/);
    // The agent is told about no approval from this page.
    expect(chat.sent).toEqual([]);
  });
});

test.describe("a gate approval and the chat", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ request }) => {
    await resetMockSessions(request);
  });

  test("an approval removes the chip of its own gate only", async ({ page }) => {
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto("/sessions/ses_gate2_pending");
    // Sent again until the page listens (it may still be loading its scripts).
    await expect(async () => {
      await page.evaluate(() =>
        window.dispatchEvent(
          new CustomEvent("gaik-wizard:chat-reference", {
            detail: { key: "gate:4", label: "Gate 1 · Vaatimukset", prefix: "Muutospyyntö Gate 1:een:" },
          }),
        ),
      );
      await expect(page.getByTestId("chat-reference")).toContainText("Gate 1", { timeout: 1000 });
    }).toPass(AFTER_ACTION);

    await page.getByTestId("gate2-actions").getByRole("button", { name: "Hyväksy ratkaisun rakenne" }).click();
    await expect(page.getByText("VAIHE 10 / 13")).toBeVisible(AFTER_ACTION);
    await expect.poll(() => chat.sent, AFTER_ACTION).toEqual(["Gate 2 hyväksytty paneelista, jatka."]);
    await expect(page.getByTestId("chat-reference")).toContainText("Gate 1");
  });

  test("the wake-up leaves the address, the open tab stays in it", async ({ page }) => {
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto("/sessions/ses_ui_basics?wake=1&tab=blueprint");
    await expect.poll(() => chat.sent, AFTER_ACTION).toEqual(["Gate 1 hyväksytty paneelista, jatka."]);
    await expect(page).toHaveURL(/\/sessions\/ses_ui_basics\?tab=blueprint$/);
  });
});

/**
 * Gate 3 approves a test run of the package that is there. wizard_api keeps
 * the digest of the package the run that passed was started on, and refuses
 * the gate (409 gate_not_ready, reason package_changed) once the package has
 * another. The mock store keeps the same two digests and refuses the same way.
 * ses_laskut stands at Gate 3.
 */
test.describe("Gate 3 and a package changed after the test run", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  const SESSION = "ses_laskut";
  const approve = (page: Page) =>
    page.getByTestId("gate3-actions").getByRole("button", { name: "Hyväksy testiajo" });
  const STALE = "Tulos on aiemmasta paketista. Hyväksy, kun nykyisen paketin ajo on onnistunut.";

  test.beforeEach(async ({ request }) => {
    await resetMockSessions(request);
  });

  test("a refused approval says to run the test again and takes the user to the run", async ({
    page,
    request,
    baseURL,
  }) => {
    // The run that passed tested the package that is there.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d1",
    });
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    await expect(approve(page)).toBeEnabled();
    await expect(page.getByTestId("gate-stale-result")).toHaveCount(0);

    // The package is changed behind the open page; the page has not read it.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", { packageDigest: "d2" });
    await approve(page).click();

    const notice = page.getByTestId("action-notice");
    await expect(notice).toContainText(
      "PoC-paketti muuttui viimeisen onnistuneen testiajon jälkeen, joten hyväksyntää ei tallennettu. Aja testi uudelleen ja hyväksy sitten.",
      AFTER_ACTION,
    );
    await expect(page).toHaveURL(/notice=package_changed/);
    // Not the notice that sends the user to the chat.
    await expect(page.getByText("Jatka chatissa, kunnes wizard esittää tuloksen.")).toHaveCount(0);
    // Nothing was approved, and the wizard is told of no approval.
    await expect(page.getByText("VAIHE 11 / 13")).toBeVisible();
    expect(chat.sent).toEqual([]);
    // The page has read the session again: the approval now waits, with its reason.
    await expect(page.getByTestId("gate-stale-result")).toHaveText(STALE);
    await expect(approve(page)).toBeDisabled();

    // The notice takes the user to the test run on the PoC tab, from whichever tab is open.
    await selectWorkspaceTab(page, "Blueprint");
    await notice.getByRole("button", { name: "Siirry testiajoon" }).click();
    await expect(page.getByRole("tab", { name: "PoC" })).toHaveAttribute("aria-selected", "true");
  });

  test("the approval waits with its reason before it is pressed, on another tab and after a reload", async ({
    page,
    request,
    baseURL,
  }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d2",
    });
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    await expect(page.getByRole("tab", { name: "Blueprint" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("gate-stale-result")).toHaveText(STALE);
    await expect(approve(page)).toBeDisabled();
    await expect(approve(page)).toHaveAccessibleDescription(STALE);
    // The run it asks for is one press away, from this tab too.
    await expect(page.getByTestId("show-run-test")).toHaveText("Aja testi uudelleen");
    // The line under the title asks for the run too, and points at no approval.
    const nowLine = page.getByTestId("now-line");
    await expect(nowLine).toHaveText(
      "PoC-paketti muuttui onnistuneen testiajon jälkeen. Aja testi uudelleen PoC-välilehdellä, niin testiajon voi hyväksyä.",
    );
    await expect(nowLine.getByRole("button")).toHaveCount(0);

    await page.reload();
    await expect(page.getByTestId("gate-stale-result")).toHaveText(STALE);
    await expect(approve(page)).toBeDisabled();

    // A run of the package that is there has passed: the gate opens.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-2", { testedPackage: "d2" });
    await page.reload();
    await expect(page.getByTestId("gate-stale-result")).toHaveCount(0);
    await expect(approve(page)).toBeEnabled();
    await expect(nowLine).toContainText("valitse sitten Hyväksy testiajo tai Pyydä muutoksia.");
    await expect(nowLine.getByRole("button", { name: "Näytä hyväksyntä sivulla" })).toBeVisible();
  });

  test("a session whose run has no digest is approved as before", async ({ page, request, baseURL }) => {
    // wizard_api without the digests, or a run recorded before they were kept.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", { packageDigest: "d2" });
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    await expect(page.getByTestId("gate-stale-result")).toHaveCount(0);
    await approve(page).click();
    await expect(page.getByText("VAIHE 12 / 13")).toBeVisible(AFTER_ACTION);
    await expect.poll(() => chat.sent, AFTER_ACTION).toEqual(["Gate 3 hyväksytty paneelista, jatka."]);
  });

  test("the PoC tab's own reading of the digests opens the gate when a run has passed since the page was read", async ({
    page,
    request,
    baseURL,
  }) => {
    // As the page reads the session, the run that passed tested another package.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d2",
    });
    // The PoC tab reads the package itself. First the same as the page, then a
    // run of the current package has been recorded (nothing reads the page again).
    const files = { tested: "d1" };
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v2",
          package_digest: "d2",
          recordedRun: "run-1",
          testedPackage: files.tested,
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) => route.fulfill({ json: { files: [] } }));
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}`);
    await expect(page.getByRole("tab", { name: "PoC" })).toHaveAttribute("aria-selected", "true");
    await expect(page.getByTestId("gate-stale-result")).toHaveText(STALE);
    await expect(approve(page)).toBeDisabled();

    files.tested = "d2";
    // The tab reads the package again when it is opened.
    await selectWorkspaceTab(page, "Blueprint");
    await selectWorkspaceTab(page, "PoC");
    await expect(page.getByTestId("gate-stale-result")).toHaveCount(0);
    await expect(approve(page)).toBeEnabled();
  });
});

/**
 * A test run with a human review step stops for a person's decision. Until a
 * second run has applied it the approval waits, and the page says the way on:
 * 16 of 27 sessions stood still here while the approval was refused with no
 * reason on the page (15 Dec 2026).
 */
test.describe("Gate 3 while the test run waits for a decision", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  const SESSION = "ses_laskut";
  const approve = (page: Page) =>
    page.getByTestId("gate3-actions").getByRole("button", { name: "Hyväksy testiajo" });

  test.beforeEach(async ({ request }) => {
    await resetMockSessions(request);
  });

  test("says what to do, takes the decision in the chat, and opens after the second run", async ({
    page,
    request,
    baseURL,
  }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", { reviewWaiting: 2 });
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    const box = page.getByTestId("gate-review-waiting");
    await expect(box).toContainText("2 kohtaa odottaa päätöstäsi");
    await expect(approve(page)).toBeDisabled();
    await expect(page.getByTestId("now-line")).toContainText("pysähtyi odottamaan päätöstäsi");
    // Nothing else on the page offers the approval that would be refused.
    await expect(page.getByRole("button", { name: "Näytä hyväksyntä sivulla" })).toHaveCount(0);

    await box.getByRole("button", { name: "Kerro päätöksesi" }).click();
    await expect(page.getByTestId("chat-reference")).toContainText("Päätös testiajon kohdista");
    await page.keyboard.type("Hyväksyn ehdotetut arvot.");
    await page.keyboard.press("Enter");
    await expect
      .poll(() => chat.sent, AFTER_ACTION)
      .toEqual([expect.stringMatching(/Päätökseni testiajon odottavista kohdista:[\s\S]*Hyväksyn ehdotetut arvot\.$/)]);

    // The second run applied the decision.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-2", { reviewWaiting: 0 });
    await page.reload();
    await expect(box).toHaveCount(0);
    await approve(page).click();
    await expect(page.getByText("VAIHE 12 / 13")).toBeVisible(AFTER_ACTION);
  });

  test("an approval from a page read before the run says why it was not saved", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", { reviewWaiting: 0 });
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    await expect(approve(page)).toBeEnabled();
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-2", { reviewWaiting: 1 });
    await approve(page).click();

    await expect(page.getByTestId("action-notice")).toContainText("odottaa vielä päätöstäsi", AFTER_ACTION);
    await expect(page.getByTestId("gate-review-waiting")).toContainText("1 kohta odottaa päätöstäsi");
    expect(chat.sent).toEqual([]);
  });

  test("a saved decision needs only one press: the bar starts the second run", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d1",
      reviewWaiting: 2,
      reviewDecided: 2,
    });
    const review = { waiting: 2, decided: 2 };
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v1",
          package_digest: "d1",
          recordedRun: "run-1",
          testedPackage: "d1",
          reviewWaiting: review.waiting,
          reviewDecided: review.decided,
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) =>
      route.fulfill({ json: { files: [{ name: "review_decision.json", bytes: 10 }] } }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    let started = 0;
    await page.route(`**/api/sessions/${SESSION}/runs`, (route) => {
      started += 1;
      // The run that applies the decision leaves nothing waiting.
      review.waiting = 0;
      review.decided = 0;
      return route.fulfill({ status: 503, json: { detail: "no sandbox" } });
    });
    await loginAsDev(page);
    await fakeChat(page);
    // From another tab of the workspace: the press opens the PoC tab and runs.
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    const box = page.getByTestId("gate-review-waiting");
    await expect(box).toContainText("Päätös on tallennettu (2/2 kohtaa).");
    await expect(box.getByRole("button", { name: "Kerro päätöksesi" })).toHaveCount(0);
    await box.getByRole("button", { name: "Aja testi uudelleen" }).click();
    await expect.poll(() => started, AFTER_ACTION).toBe(1);
    await expect(page.getByRole("tab", { name: "PoC" })).toHaveAttribute("aria-selected", "true");
    // Pressed once, started once.
    await page.waitForTimeout(1500);
    expect(started).toBe(1);
  });

  test("a press that waits for the wizard is answered by the run started meanwhile", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d1",
    });
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v1",
          package_digest: "d1",
          recordedRun: "run-1",
          testedPackage: "d1",
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) =>
      route.fulfill({ json: { files: [{ name: "a.txt", bytes: 10 }] } }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    let started = 0;
    await page.route(`**/api/sessions/${SESSION}/runs`, (route) => {
      started += 1;
      return route.fulfill({ status: 503, json: { detail: "no sandbox" } });
    });
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=poc`);
    const run = page.getByTestId("poc-run-sandbox");
    await expect(run).toBeEnabled(AFTER_ACTION);

    // The wizard is replying, so the press outside the tab waits.
    const send = (type: string, detail: unknown) =>
      page.evaluate(([t, d]) => window.dispatchEvent(new CustomEvent(t as string, { detail: d })), [type, detail]);
    await send("gaik-wizard:chat-replying", true);
    await send("gaik-wizard:workspace-show", "run-test");
    expect(started).toBe(0);
    await run.click();
    await expect.poll(() => started, AFTER_ACTION).toBe(1);

    await send("gaik-wizard:chat-replying", false);
    await page.waitForTimeout(1500);
    expect(started).toBe(1);
  });

  test("a run found after a reload answers the press, and the bar says it is going", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d1",
      latestRun: "run-2",
      reviewWaiting: 2,
      reviewDecided: 2,
    });
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v1",
          package_digest: "d1",
          recordedRun: "run-1",
          testedPackage: "d1",
          reviewWaiting: 2,
          reviewDecided: 2,
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) => route.fulfill({ json: { files: [] } }));
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    let started = 0;
    await page.route(`**/api/sessions/${SESSION}/runs`, (route) => {
      started += 1;
      return route.fulfill({ status: 503, json: { detail: "no sandbox" } });
    });
    // The page hears late that the run is going, and the run ends when told to.
    let tell = () => {};
    const told = new Promise<void>((resolve) => (tell = resolve));
    let end = () => {};
    const ended = new Promise<void>((resolve) => (end = resolve));
    await page.route(`**/api/sessions/${SESSION}/runs/run-2`, async (route) => {
      await told;
      await route.fulfill({ json: { run_id: "run-2", phase: "running", finished: false, message: null } });
    });
    await page.route(`**/api/sessions/${SESSION}/runs/run-2/stream`, async (route) => {
      await ended;
      await route.fulfill({
        contentType: "text/event-stream",
        body: `data: ${JSON.stringify({ done: true, phase: "failed", message: null, reason: "stopped" })}\n\n`,
      });
    });
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    const box = page.getByTestId("gate-review-waiting");
    const again = box.getByRole("button", { name: "Aja testi uudelleen" });
    await again.click();
    await expect(page.getByRole("tab", { name: "PoC" })).toHaveAttribute("aria-selected", "true");
    await page.waitForTimeout(1000);
    expect(started).toBe(0);

    tell();
    await expect(again).toHaveCount(0);
    // From another tab of the workspace too.
    await selectWorkspaceTab(page, "Blueprint");
    await page.waitForTimeout(500);
    await expect(again).toHaveCount(0);

    await selectWorkspaceTab(page, "PoC");
    end();
    await expect(again).toBeVisible(AFTER_ACTION);
    await page.waitForTimeout(1500);
    expect(started).toBe(0);
  });

  test("a second run that handled none of its files keeps the approval closed and says so", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      testedPackage: "d1",
      packageDigest: "d1",
      reviewWaiting: 2,
      reviewDecided: 2,
    });
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v1",
          package_digest: "d1",
          recordedRun: "run-1",
          testedPackage: "d1",
          reviewWaiting: 2,
          reviewDecided: 2,
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) =>
      route.fulfill({ json: { files: [{ name: "review_decision.json", bytes: 10 }] } }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    await page.route(`**/api/sessions/${SESSION}/runs`, (route) =>
      route.fulfill({ status: 201, json: { run_id: "run-2", phase: "pending", inputs: ["a.txt", "b.txt"] } }),
    );
    const frames = [
      { log: "SKIPPED a.txt: APIConnectionError" },
      { log: "INPUTS: processed 0 of 2" },
      { done: true, phase: "failed", message: null, reason: "The run processed none", nothing_processed: 2 },
    ];
    await page.route(`**/api/sessions/${SESSION}/runs/run-2/stream`, (route) =>
      route.fulfill({
        contentType: "text/event-stream",
        body: frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join(""),
      }),
    );
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=poc`);
    const box = page.getByTestId("gate-review-waiting");
    await box.getByRole("button", { name: "Aja testi uudelleen" }).click();

    const told = page.getByTestId("poc-run-nothing-processed");
    await expect(told).toContainText("Testi ei käsitellyt yhtään tiedostoa (2 jäi käsittelemättä)", AFTER_ACTION);
    await expect(told).toContainText("Aja testi uudelleen");
    await expect(approve(page)).toBeDisabled();
    // The decision is still saved, and one press tries again.
    await expect(box.getByRole("button", { name: "Aja testi uudelleen" })).toBeEnabled();
  });

  test("the user can go on without a decision", async ({ page, request, baseURL }) => {
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", { reviewWaiting: 2 });
    await loginAsDev(page);
    const chat = await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    await page.getByRole("button", { name: "Hyväksy ilman päätöstä" }).click();
    await expect(page.getByText("VAIHE 12 / 13")).toBeVisible(AFTER_ACTION);
    await expect.poll(() => chat.sent, AFTER_ACTION).toEqual(["Gate 3 hyväksytty paneelista, jatka."]);
  });

  test("the approval history says how many items were left undecided", async ({ page, request, baseURL }) => {
    const entry = { gate: "gate_3", by_name: "maija@example.com", at: "2026-12-16T10:00:00Z" };
    await setMockSessionStep(request, baseURL as string, SESSION, 12, "run-1", {
      approval: {
        mode: "self",
        history: [
          { ...entry, action: "approved", waiting: 2 },
          { ...entry, gate: "gate_2", action: "approved" },
        ],
      },
    });
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}`);
    const history = page.getByTestId("approval-history");
    await history.getByText("Hyväksynnät").click();
    await expect(history.getByRole("listitem").first()).toContainText(
      "Gate 3 hyväksytty: maija@example.com (Päättämättä jätettyjä testiajon kohtia: 2)",
    );
    await expect(history.getByRole("listitem").last()).not.toContainText("Päättämättä");
  });

  const secondPerson = { mode: "poc" as const, needs_second: ["gate_3"], approvers: 1, history: [] };

  test("the tick to leave items undecided is for the number it was made on", async ({ page, request, baseURL }) => {
    const same = { testedPackage: "d1", packageDigest: "d1" };
    let waiting = 2;
    const at = (reviewWaiting: number) => {
      waiting = reviewWaiting;
      return setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
        ...same,
        reviewWaiting,
        approval: secondPerson,
      });
    };
    await page.route(`**/api/sessions/${SESSION}/poc/files`, (route) =>
      route.fulfill({
        json: {
          generated: true,
          ready: true,
          problems: [],
          files: ["run_poc.py"],
          version: "v1",
          package_digest: "d1",
          recordedRun: "run-1",
          testedPackage: "d1",
          reviewWaiting: waiting,
          reviewDecided: 0,
        },
      }),
    );
    await page.route(`**/api/sessions/${SESSION}/poc/input`, (route) => route.fulfill({ json: { files: [] } }));
    await page.route(`**/api/sessions/${SESSION}/poc/check`, (route) =>
      route.fulfill({ status: 503, json: { detail: "no sandbox" } }),
    );
    await at(2);
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=poc`);
    const bar = page.getByTestId("gate3-actions");
    const tick = bar.getByRole("checkbox", { name: "Lähetä, vaikka testiajon kohtia on päättämättä" });
    const send = bar.getByRole("button", { name: "Lähetä hyväksyttäväksi" });
    await tick.check();
    await expect(send).toBeEnabled();

    // Another run leaves three; the page hears of it with the wizard's next reply.
    // Neither that run nor one that leaves two others takes the earlier tick.
    for (const n of [3, 2]) {
      await at(n);
      await page.getByRole("textbox", { name: "Viesti wizardille" }).fill("Hei");
      await page.keyboard.press("Enter");
      await expect(bar).toContainText(`${n} kohtaa odottaa`, AFTER_ACTION);
      await expect(tick).not.toBeChecked();
      await expect(send).toBeDisabled();
    }
  });

  test("once sent to a second person, the bar no longer says it cannot be approved", async ({ page, request, baseURL }) => {
    const asked = { gate: "gate_3", at: "2026-12-16T10:00:00Z", fingerprint: "f1", waiting: 2 };
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-1", {
      reviewWaiting: 2,
      approval: { ...secondPerson, request: asked },
    });
    await loginAsDev(page);
    await fakeChat(page);
    await page.goto(`/sessions/${SESSION}?tab=blueprint`);
    const box = page.getByTestId("gate-review-waiting");
    await expect(box).toContainText("Päättämättä jätettyjä testiajon kohtia: 2.");
    await expect(box).not.toContainText("ei voi vielä hyväksyä");
    await expect(page.getByTestId("approval-sent")).toContainText("Odottaa toisen henkilön hyväksyntää");
    await expect(page.getByText("Testiajo on toisen henkilön tarkistettavana.")).toBeVisible();
    await expect(page.getByText("Testiajo pysähtyi odottamaan päätöstäsi")).toHaveCount(0);
    // The decision can still be given.
    await expect(box.getByRole("button", { name: "Kerro päätöksesi" })).toBeEnabled();

    // A later run left another number: that is not what was sent.
    await setMockSessionStep(request, baseURL as string, SESSION, 11, "run-2", { reviewWaiting: 3 });
    await page.reload();
    await expect(box).toContainText("3 kohtaa odottaa päätöstäsi");
    await expect(box).not.toContainText("Päättämättä jätettyjä");
  });
});
