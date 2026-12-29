import { test, expect, type Page } from "@playwright/test";
import { DEV_USERS, loginAsDev, openAccountMenu, signOutDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { answerRecordingChoice, createSession, hydrated } from "./helpers/session";
import { uploadTimeoutMs } from "../lib/chat-attachments";
import { BACKGROUND_SENTENCES } from "../lib/chat-background";

/**
 * Files attached on the start view (components/start-view): they wait in the
 * page until the first message has created the session, are uploaded to it,
 * and go with that message by the names the session gave them
 * (lib/first-message). Without wizard_api the upload route only checks the
 * file's type and keeps nothing, so the session's drafts are faked where a
 * test needs them.
 */

type Sent = { message: string; attachments?: string[] };

async function fakeChat(page: Page) {
  const sent: Sent[] = [];
  const body = [{ delta: "Selvä." }, { done: true }].map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  await page.route("**/api/sessions/*/chat", (route) => {
    if (route.request().method() !== "POST") return route.continue();
    sent.push(route.request().postDataJSON() as Sent);
    return route.fulfill({ status: 200, contentType: "text/event-stream", body });
  });
  return sent;
}

type Draft = { name: string; bytes: number; personal_data?: { found: Record<string, number> } };

/** The session's files no message took yet, as wizard_api would list them; uploads pass. */
async function fakeDrafts(page: Page, files: Draft[]) {
  await page.route("**/api/sessions/*/attachments", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ files }) })
      : route.fallback(),
  );
}

/** The uploads stay on their way until `arrive`; the session then takes them, as without this. */
async function holdUploads(page: Page) {
  let arrive = () => {};
  const arrived = new Promise<void>((resolve) => (arrive = resolve));
  let left = () => {};
  const onTheirWay = new Promise<void>((resolve) => (left = resolve));
  await page.route("**/api/sessions/*/attachments", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    left();
    await arrived;
    // The page that was sending it may be gone.
    await route.continue().catch(() => {});
  });
  return { arrive, onTheirWay };
}

/**
 * What only wizard_api tells a page (the user's tier, the reviews asked for),
 * put into the pages the app sends as the user moves inside it: these props,
 * as the server wrote them, get the other value.
 */
async function givePages(page: Page, props: Record<string, { from: unknown; to: unknown }>) {
  const prop = (name: string, value: unknown) => `"${name}":${JSON.stringify(value)}`;
  await page.route("**/*", async (route) => {
    if (route.request().method() !== "GET" || route.request().headers().rsc !== "1") return route.fallback();
    const response = await route.fetch();
    const body = Object.entries(props).reduce(
      (text, [name, { from, to }]) => text.replaceAll(prop(name, from), prop(name, to)),
      await response.text(),
    );
    await route.fulfill({ response, body });
  });
}

const keptInTab = (page: Page) => page.evaluate(() => JSON.stringify({ ...window.sessionStorage }));

/** The drafts listing has come back and what it says is drawn. */
async function draftsShown(page: Page, listing: Promise<unknown>) {
  await listing;
  await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
}
const draftsListed = (page: Page) =>
  page.waitForResponse((r) => r.url().endsWith("/attachments") && r.request().method() === "GET");

const file = (name: string) => ({
  name,
  mimeType: "application/octet-stream",
  buffer: Buffer.from("not a real document"),
});

const start = (page: Page) => page.getByTestId("start-view");
const startField = (page: Page) => start(page).locator('textarea[name="message"]');
const picker = (page: Page) => page.getByTestId("chat-attach-input");
const chips = (page: Page) => page.getByTestId("chat-attachment");
const field = (page: Page) => page.locator('textarea[name="message"]');
const refusedChips = (page: Page) => page.locator('[data-testid="chat-attachment"][data-state="failed"]');
const saidByUser = (page: Page) => page.locator('[data-testid="chat-message"][data-role="user"]');
// A session starts with a server action: on a busy dev server it takes a few seconds.
const AFTER_ACTION = { timeout: 20_000 };

test.describe("files attached on the start view", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page, request }) => {
    await resetMockSessions(request);
    // The second dev user starts without sessions.
    await loginAsDev(page, DEV_USERS.secondary);
    await hydrated(page);
  });

  test("a file picked before the first message goes with it, and shows under it", async ({ page }) => {
    const sent = await fakeChat(page);
    // The session's drafts list the file until the message takes it: it is
    // the message's, never a chip in the session's field as well.
    await fakeDrafts(page, [{ name: "reklamaatiot.xlsx", bytes: 19 }]);
    await expect(start(page).getByTestId("chat-attach")).toBeVisible();

    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toHaveAttribute("data-state", "ready");
    await expect(page.getByTestId("chat-attachments")).toContainText("henkilötietoja");

    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    const listed = draftsListed(page);
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    // While the message waits for the recording answer, its file is under it only.
    await draftsShown(page, listed);
    await expect(saidByUser(page).getByTestId("chat-message-attachments")).toContainText("reklamaatiot.xlsx");
    expect(await chips(page).count()).toBe(0);
    await answerRecordingChoice(page);

    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["reklamaatiot.xlsx"]);
    expect(sent[0].message).toContain("Luokittele saapuvat reklamaatiot.");
    const shown = page.locator('[data-testid="chat-message"][data-role="user"]').first();
    await expect(shown.getByTestId("chat-message-attachments")).toContainText("reklamaatiot.xlsx");
    await expect(chips(page)).toHaveCount(0);
  });

  test("files alone start a session: the message asks the wizard to look at them", async ({ page }) => {
    const sent = await fakeChat(page);
    const send = start(page).locator('button[type="submit"]');

    await picker(page).setInputFiles([file("prosessi.docx"), file("lomake.pdf")]);
    await expect(chips(page)).toHaveCount(2);
    await send.click();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);

    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["prosessi.docx", "lomake.pdf"]);
    expect(sent[0].message).toContain("Katso liitteet.");
  });

  test("a file the session refuses keeps the message in the field, with the reason and the files that arrived", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    // wizard_api would hold the file that arrived as a draft.
    await fakeDrafts(page, [{ name: "kuva.png", bytes: 19 }]);

    await picker(page).setInputFiles([file("ohjelma.exe"), file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);

    // Nothing went out: the words, the arrived file and the refused one wait in the field.
    await expect(field(page)).toHaveValue("Tunnista kuvista viat.");
    await expect(page.locator('[data-testid="chat-attachment"][data-state="failed"]')).toContainText("ohjelma.exe");
    await expect(page.getByTestId("chat-attachment-error")).toContainText("ohjelma.exe");
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toContainText("kuva.png");
    expect(sent).toHaveLength(0);

    // The refused one is taken off; the message goes with the file that arrived.
    await page.getByRole("button", { name: "Poista liite: ohjelma.exe" }).click();
    await expect(page.getByTestId("chat-attachment-error")).toHaveCount(0);
    await expect(field(page)).toBeEditable();
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["kuva.png"]);
    expect(sent[0].message).toContain("Tunnista kuvista viat.");
  });

  test("a message takes at most five files, and one taken off is gone before the send", async ({ page }) => {
    const sent = await fakeChat(page);
    await picker(page).setInputFiles(["a", "b", "c", "d", "e", "f"].map((n) => file(`${n}.txt`)));
    await expect(chips(page)).toHaveCount(5);
    await expect(page.getByTestId("chat-attachments")).toContainText("enintään 5");
    await expect(start(page).getByTestId("chat-attach")).toBeDisabled();

    await page.getByRole("button", { name: "Poista liite: c.txt" }).click();
    await expect(chips(page)).toHaveCount(4);
    await expect(page.getByTestId("chat-attachments")).not.toContainText("c.txt");
    await expect(start(page).getByTestId("chat-attach")).toBeEnabled();

    await startField(page).fill("Tiivistä muistiot.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["a.txt", "b.txt", "d.txt", "e.txt"]);
  });

  test("a first message the wizard refuses is back in the field with its files, to send again", async ({ page }) => {
    const sent: Sent[] = [];
    let refuse = true;
    const reply = [{ delta: "Selvä." }, { done: true }].map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
    // The wizard has no room for another session at first. Without wizard_api
    // the session lists no drafts, so the files come back from the page itself.
    await page.route("**/api/sessions/*/chat", (route) => {
      if (route.request().method() !== "POST") return route.continue();
      sent.push(route.request().postDataJSON() as Sent);
      return refuse
        ? route.fulfill({ status: 503, body: "" })
        : route.fulfill({ status: 200, contentType: "text/event-stream", body: reply });
    });

    await picker(page).setInputFiles([file("sopimus.pdf")]);
    await startField(page).fill("Poimi sopimuksista irtisanomisajat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);

    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["sopimus.pdf"]);
    await expect(field(page)).toHaveValue("Poimi sopimuksista irtisanomisajat.");
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toHaveAttribute("data-state", "ready");
    await expect(chips(page).first()).toContainText("sopimus.pdf");

    refuse = false;
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(2);
    expect(sent[1].attachments).toEqual(["sopimus.pdf"]);
    await expect(chips(page)).toHaveCount(0);
  });

  test("refused files stay after a reload until taken off, and the message is never sent by itself", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    await picker(page).setInputFiles([file("ohjelma.exe"), file("asennus.bat"), file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    const refused = refusedChips(page);
    await expect(refused).toHaveCount(2);

    await page.reload();
    await hydrated(page);
    await expect(refused).toHaveCount(2);
    await expect(field(page)).toHaveValue("Tunnista kuvista viat.");

    await page.getByRole("button", { name: "Poista liite: ohjelma.exe" }).click();
    await expect(refused).toHaveCount(1);
    await page.reload();
    await hydrated(page);
    await expect(refused).toHaveCount(1);
    await expect(refused.first()).toContainText("asennus.bat");
    await expect(field(page)).toHaveValue("Tunnista kuvista viat.");
    expect(sent).toHaveLength(0);
  });

  test("a session opened while its file is on its way shows the message, which goes out once the file is there", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    // The session may list the file before this page has heard that it arrived.
    await fakeDrafts(page, [{ name: "reklamaatiot.xlsx", bytes: 19 }]);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;

    // The session is in the sidebar already.
    const listed = draftsListed(page);
    await page.getByTestId("session-card").first().click();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(saidByUser(page)).toContainText("Luokittele saapuvat reklamaatiot.");
    await expect(saidByUser(page).locator('[data-state="uploading"]')).toContainText("reklamaatiot.xlsx");
    await draftsShown(page, listed);
    expect(await chips(page).count()).toBe(0);

    // The recording answer alone does not send it: it waits for its file.
    await answerRecordingChoice(page);
    await expect(page.getByTestId("recording-allow")).toHaveCount(0);
    await expect(field(page)).not.toBeEditable();
    expect(sent).toHaveLength(0);

    uploads.arrive();
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["reklamaatiot.xlsx"]);
    expect(sent[0].message).toContain("Luokittele saapuvat reklamaatiot.");
    await expect(saidByUser(page)).toHaveCount(1);
    await expect(saidByUser(page).locator('[data-state="uploading"]')).toHaveCount(0);
    await expect(chips(page)).toHaveCount(0);
    await expect(field(page)).toBeEditable();
  });

  test("a file refused after its session was opened puts the message in the field, with the reason", async ({ page }) => {
    const sent = await fakeChat(page);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("ohjelma.exe")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;
    await page.getByTestId("session-card").first().click();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(saidByUser(page)).toContainText("Tunnista kuvista viat.");

    uploads.arrive();
    await expect(field(page)).toHaveValue("Tunnista kuvista viat.");
    await expect(refusedChips(page)).toContainText("ohjelma.exe");
    await expect(saidByUser(page)).toHaveCount(0);
    expect(sent).toHaveLength(0);
  });

  test("a reload while a file is on its way puts the message in the field and says the file did not arrive", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;
    await page.getByTestId("session-card").first().click();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(saidByUser(page)).toContainText("Luokittele saapuvat reklamaatiot.");

    await page.reload();
    await hydrated(page);
    await answerRecordingChoice(page);
    await expect(field(page)).toHaveValue("Luokittele saapuvat reklamaatiot.");
    await expect(field(page)).toBeEditable();
    await expect(refusedChips(page)).toContainText("reklamaatiot.xlsx");
    await expect(page.getByTestId("chat-attachment-error")).toContainText("Tiedostoa ei saatu liitettyä");
    expect(sent).toHaveLength(0);
    uploads.arrive();
  });

  test("a user who went on to another page while a file was on its way stays there, and the message waits in its session", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;
    const session = await page.getByTestId("session-card").first().getAttribute("href");
    await (await openAccountMenu(page)).getByRole("link", { name: "Tietosuoja" }).click();
    await page.waitForURL(/tietosuoja|privacy/, AFTER_ACTION);

    const taken = page.waitForResponse((r) => r.url().endsWith("/attachments") && r.request().method() === "POST");
    uploads.arrive();
    await taken;
    await expect(page.waitForURL(`**${session}`, { timeout: 4_000 })).rejects.toThrow("Timeout");

    await page.goBack();
    await page.locator(`[data-testid="session-card"][href="${session}"]`).click();
    await page.waitForURL(`**${session}`, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["reklamaatiot.xlsx"]);
  });

  test("a file that seems to contain personal data is warned of before the message goes out", async ({ page }) => {
    const sent = await fakeChat(page);
    const personal_data = { found: { email: 2 } };
    await fakeDrafts(page, [{ name: "asiakkaat.csv", bytes: 19, personal_data }]);
    await page.route("**/api/sessions/*/attachments", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({
            status: 201,
            contentType: "application/json",
            body: JSON.stringify({ name: "asiakkaat.csv", bytes: 19, personal_data }),
          })
        : route.fallback(),
    );
    await picker(page).setInputFiles([file("asiakkaat.csv")]);
    await startField(page).fill("Ryhmittele asiakkaat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);

    await expect(field(page)).toHaveValue("Ryhmittele asiakkaat.");
    await expect(page.getByTestId("chat-attachment-personal-data")).toContainText(
      "asiakkaat.csv: Tiedostossa näyttää olevan henkilötietoja: sähköpostiosoitteita (2)",
    );
    expect(sent).toHaveLength(0);

    // The user has seen it and sends the message as it is.
    await expect(field(page)).toBeEditable();
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["asiakkaat.csv"]);
  });

  test("a file the content check refused can be sent for review from the session, also once it is taken off", async ({
    page,
  }) => {
    const reference = "1b4e28ba-2fa1-41d2-883f-0016d3cca427";
    await page.route("**/api/sessions/*/attachments", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({ status: 422, json: { error: "attachment_refused", message: "Tiedosto hylättiin.", reference } })
        : route.fallback(),
    );
    await picker(page).setInputFiles([file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(refusedChips(page)).toContainText("kuva.png");
    await expect(page.getByTestId("upload-appeal-reference")).toHaveText(reference);

    await page.getByRole("button", { name: "Poista liite: kuva.png" }).click();
    await expect(refusedChips(page)).toHaveCount(0);
    await expect(page.getByTestId("upload-appeal")).toHaveCount(1);
    await expect(page.getByTestId("upload-appeal")).toContainText("kuva.png");
  });

  test("a refused file that is with a reviewer already is not offered for review again once the page is loaded anew", async ({
    page,
  }) => {
    const reference = "1b4e28ba-2fa1-41d2-883f-0016d3cca427";
    await page.route("**/api/sessions/*/attachments", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({ status: 422, json: { error: "attachment_refused", message: "Tiedosto hylättiin.", reference } })
        : route.fallback(),
    );
    await picker(page).setInputFiles([file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(page.getByTestId("upload-appeal")).toHaveCount(1);

    const review = { reference, kind: "png", asked_at: new Date().toISOString(), decision: null, file_kept: true };
    await givePages(page, { uploadReviews: { from: [], to: [review] } });
    const session = new URL(page.url()).pathname;
    await page.goto("/");
    await hydrated(page);
    await page.locator(`[data-testid="session-card"][href="${session}"]`).click();
    await page.waitForURL(`**${session}`, AFTER_ACTION);
    await expect(page.getByTestId("upload-review-status")).toContainText(reference.slice(0, 8));
    await expect(refusedChips(page)).toContainText("kuva.png");
    await expect(page.getByTestId("upload-appeal")).toHaveCount(0);
  });

  test("a file that arrived is in the field beside a refused one also when the session cannot list its files", async ({
    page,
  }) => {
    await page.route("**/api/sessions/*/attachments", (route) =>
      route.request().method() === "GET" ? route.fulfill({ status: 502, json: { files: [] } }) : route.fallback(),
    );
    await picker(page).setInputFiles([file("ohjelma.exe"), file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(refusedChips(page)).toContainText("ohjelma.exe");
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toContainText("kuva.png");
  });

  test("a first message that waits in its session is gone from the browser after signing out", async ({ page }) => {
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(saidByUser(page)).toContainText("Luokittele saapuvat reklamaatiot.");
    expect(await keptInTab(page)).toContain("reklamaatiot.xlsx");

    await signOutDev(page);
    expect(await keptInTab(page)).not.toContain("reklamaatiot");
  });

  test("a sign-out while the session is being created leaves nothing of the message in the browser", async ({ page }) => {
    let create = () => {};
    const held = new Promise<void>((resolve) => (create = resolve));
    let actions = 0;
    await page.route("**/*", async (route) => {
      const request = route.request();
      if (request.method() !== "POST" || !request.headers()["next-action"]) return route.fallback();
      if (actions++ === 0) await held;
      await route.continue().catch(() => {});
    });
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await expect.poll(() => actions).toBe(1);
    const menu = await openAccountMenu(page);
    await menu.getByRole("button", { name: "Kirjaudu ulos" }).click();
    const created = page.waitForResponse((r) => Boolean(r.request().headers()["next-action"]));
    create();
    await created;
    await page.waitForURL("/login", AFTER_ACTION);
    expect(await keptInTab(page)).not.toContain("reklamaatiot");
  });

  test("a sign-out in another tab while the session is being created leaves the start view free", async ({
    page,
    context,
  }) => {
    let create = () => {};
    const held = new Promise<void>((resolve) => (create = resolve));
    let actions = 0;
    await page.route("**/*", async (route) => {
      const request = route.request();
      if (request.method() !== "POST" || !request.headers()["next-action"]) return route.fallback();
      if (actions++ === 0) await held;
      await route.continue().catch(() => {});
    });
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await expect.poll(() => actions).toBe(1);
    await expect(startField(page)).not.toBeEditable();

    const other = await context.newPage();
    await other.goto("/");
    await hydrated(other);
    await signOutDev(other);
    await loginAsDev(other, DEV_USERS.secondary);
    create();
    await expect(startField(page)).toBeEditable(AFTER_ACTION);
    expect(await keptInTab(page)).not.toContain("reklamaatiot");
  });

  test("a sign-out in another tab opens the field of a session that waited for its file", async ({ page, context }) => {
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;
    await page.getByTestId("session-card").first().click();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(page.getByTestId("recording-allow")).toHaveCount(0);
    await expect(saidByUser(page)).toHaveCount(1);
    await expect(field(page)).not.toBeEditable();

    const other = await context.newPage();
    await other.goto("/");
    await hydrated(other);
    await signOutDev(other);
    await expect(saidByUser(page)).toHaveCount(0);
    await expect(field(page)).toBeEditable();
    uploads.arrive();
  });

  test("the message of a session deleted during the upload goes from the browser with it", async ({ page }) => {
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;
    expect(await keptInTab(page)).toContain("reklamaatiot");

    await page.getByTestId("session-actions").first().click();
    await page.getByTestId("delete-session-open").first().click();
    const name = await page.locator("dialog[open] p").nth(1).innerText();
    await page.getByTestId("delete-session-confirmation").fill(name);
    await page.getByTestId("delete-session-confirm").click();
    await expect(page.getByTestId("session-card")).toHaveCount(0, AFTER_ACTION);
    expect(await keptInTab(page)).not.toContain("reklamaatiot");

    const ended = page.waitForResponse((r) => r.url().endsWith("/attachments") && r.request().method() === "POST");
    uploads.arrive();
    await ended;
    expect(await keptInTab(page)).not.toContain("reklamaatiot");
  });

  test("a deletion the server refuses leaves the message of the session as it was", async ({ page, context }) => {
    await fakeDrafts(page, [{ name: "reklamaatiot.xlsx", bytes: 19 }]);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;

    // Renamed in another tab: the name this tab asks for is no longer right.
    const other = await context.newPage();
    await other.goto("/");
    await hydrated(other);
    await other.getByTestId("session-actions").first().click();
    await other.getByTestId("rename-session").first().click();
    await other.getByTestId("rename-session-input").fill("Uusi nimi");
    await other.getByTestId("rename-session-input").press("Enter");
    await expect(other.getByTestId("session-card").first()).toContainText("Uusi nimi");

    await page.getByTestId("session-actions").first().click();
    await page.getByTestId("delete-session-open").first().click();
    const name = await page.locator("dialog[open] p").nth(1).innerText();
    await page.getByTestId("delete-session-confirmation").fill(name);
    await page.getByTestId("delete-session-confirm").click();
    await expect(page.locator("dialog[open]").getByRole("alert")).toBeVisible();
    expect(await keptInTab(page)).toContain("reklamaatiot");
    await page.keyboard.press("Escape");

    uploads.arrive();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await expect(saidByUser(page).first()).toContainText("Luokittele saapuvat reklamaatiot.");
  });

  test("the message of the open session goes from the browser as the session is deleted", async ({ page }) => {
    await picker(page).setInputFiles([file("ohjelma.exe")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(field(page)).toHaveValue("Luokittele saapuvat reklamaatiot.");
    expect(await keptInTab(page)).toContain("reklamaatiot");

    await page.getByTestId("session-actions").first().click();
    await page.getByTestId("delete-session-open").first().click();
    const name = await page.locator("dialog[open] p").nth(1).innerText();
    await page.getByTestId("delete-session-confirmation").fill(name);
    await page.getByTestId("delete-session-confirm").click();
    await page.waitForURL("/", AFTER_ACTION);
    await expect(start(page)).toBeVisible();
    expect(await keptInTab(page)).not.toContain("reklamaatiot");
  });

  test("a ZIP downloaded during the upload does not keep the new session from opening", async ({ page }) => {
    await createSession(page, "Toinen sessio");
    await page.goto("/");
    await hydrated(page);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;

    const other = page.getByTestId("session-card").filter({ hasText: "Toinen sessio" });
    const id = (await other.getAttribute("href"))!.split("/").pop();
    await page.route(`**/api/sessions/${id}/export*`, (route) =>
      route.fulfill({
        status: 200,
        headers: { "content-type": "application/zip", "content-disposition": 'attachment; filename="sessio.zip"' },
        body: "PK",
      }),
    );
    const downloaded = page.waitForEvent("download");
    await page.locator("li, div").filter({ has: other }).last().getByTestId("session-actions").click();
    await page.locator(`a[href="/api/sessions/${id}/export"]`).click();
    await downloaded;

    uploads.arrive();
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    expect(page.url()).not.toContain(id);
    await expect(saidByUser(page).first()).toContainText("Luokittele saapuvat reklamaatiot.");
  });

  test("a user who has chosen another session, still loading as the upload ends, gets that one", async ({ page }) => {
    const chosen = `/sessions/${await createSession(page, "Toinen sessio")}`;
    await page.goto("/");
    await hydrated(page);
    const uploads = await holdUploads(page);
    await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
    await startField(page).fill("Luokittele saapuvat reklamaatiot.");
    await startField(page).press("Enter");
    await uploads.onTheirWay;

    let load = () => {};
    const loading = new Promise<void>((resolve) => (load = resolve));
    await page.route(`**${chosen}*`, async (route) => {
      await loading;
      await route.continue().catch(() => {});
    });
    const opened: string[] = [];
    page.on("framenavigated", (frame) => {
      const { pathname } = new URL(frame.url());
      if (pathname !== "/") opened.push(pathname);
    });
    await page.locator(`[data-testid="session-card"][href="${chosen}"]`).click();
    const ended = page.waitForResponse((r) => r.url().endsWith("/attachments") && r.request().method() === "POST");
    uploads.arrive();
    await ended;
    // Long enough for the new session to open, if the page were to go there.
    await expect(page.waitForURL(/\/sessions\//, { timeout: 4_000 })).rejects.toThrow("Timeout");
    load();
    await page.waitForURL(`**${chosen}`, AFTER_ACTION);
    expect(opened).toEqual([chosen]);
  });

  for (const listing of ["lists", "cannot list"]) {
    test(`a message whose conversation began in another tab during the upload waits in the field with its file: the session ${listing} it`, async ({
      page,
      context,
    }) => {
      const sent = await fakeChat(page);
      if (listing === "lists") await fakeDrafts(page, [{ name: "reklamaatiot.xlsx", bytes: 19 }]);
      else
        await page.route("**/api/sessions/*/attachments", (route) =>
          route.request().method() === "GET" ? route.abort() : route.fallback(),
        );
      const uploads = await holdUploads(page);
      await picker(page).setInputFiles([file("reklamaatiot.xlsx")]);
      await startField(page).fill("Luokittele saapuvat reklamaatiot.");
      await startField(page).press("Enter");
      await uploads.onTheirWay;
      const session = await page.getByTestId("session-card").first().getAttribute("href");

      const other = await context.newPage();
      await other.goto(session!);
      await hydrated(other);
      await answerRecordingChoice(other);
      await field(other).fill("Hei, aloitetaan.");
      await field(other).press("Enter");
      // The reply is whole: the button that stops it is the one that sends again.
      await expect(other.locator('[data-testid="chat-message"][data-role="assistant"]').last()).toContainText(
        /\w{5,}/,
        AFTER_ACTION,
      );
      await expect
        .poll(async () => ((await (await other.request.get(session!)).text()).match(/Hei, aloitetaan\./g) ?? []).length, AFTER_ACTION)
        .toBeGreaterThan(0);

      uploads.arrive();
      await page.waitForURL(`**${session}`, AFTER_ACTION);
      await expect(saidByUser(page).first()).toContainText("Hei, aloitetaan.");
      await expect(field(page)).toHaveValue("Luokittele saapuvat reklamaatiot.");
      await expect(chips(page)).toContainText("reklamaatiot.xlsx");
      expect(sent).toHaveLength(0);
    });
  }

  test("a message waiting in the field cannot be sent before the session has listed its files", async ({ page }) => {
    const sent = await fakeChat(page);
    const personal_data = { found: { email: 2 } };
    let list = () => {};
    const listed = new Promise<void>((resolve) => (list = resolve));
    await page.route("**/api/sessions/*/attachments", async (route) => {
      if (route.request().method() === "POST") {
        return route.fulfill({ status: 201, json: { name: "asiakkaat.csv", bytes: 19, personal_data } });
      }
      await listed;
      await route
        .fulfill({ status: 200, json: { files: [{ name: "asiakkaat.csv", bytes: 19, personal_data }] } })
        .catch(() => {});
    });
    await picker(page).setInputFiles([file("asiakkaat.csv")]);
    await startField(page).fill("Ryhmittele asiakkaat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(field(page)).toHaveValue("Ryhmittele asiakkaat.");
    await expect(field(page)).toBeEditable();
    await expect(page.getByRole("button", { name: "Lähetä" })).toBeDisabled();
    await field(page).press("Enter");
    await expect(field(page)).toHaveValue("Ryhmittele asiakkaat.");
    expect(sent).toHaveLength(0);

    list();
    await expect(page.getByTestId("chat-attachment-personal-data")).toContainText("asiakkaat.csv");
    await expect(page.getByRole("button", { name: "Lähetä" })).toBeEnabled();
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["asiakkaat.csv"]);
  });

  test("a message waiting in a session opened during the upload is not sent before its files are listed", async ({
    page,
  }) => {
    const sent = await fakeChat(page);
    const personal_data = { found: { email: 2 } };
    let arrive = () => {};
    const arrived = new Promise<void>((resolve) => (arrive = resolve));
    let list = () => {};
    const listed = new Promise<void>((resolve) => (list = resolve));
    let there = false;
    await page.route("**/api/sessions/*/attachments", async (route) => {
      if (route.request().method() === "POST") {
        await arrived;
        there = true;
        return route.fulfill({ status: 201, json: { name: "asiakkaat.csv", bytes: 19, personal_data } });
      }
      // Asked as the session opens, there is nothing to list yet.
      if (!there) return route.fulfill({ status: 200, json: { files: [] } });
      await listed;
      await route
        .fulfill({ status: 200, json: { files: [{ name: "asiakkaat.csv", bytes: 19, personal_data }] } })
        .catch(() => {});
    });
    await picker(page).setInputFiles([file("asiakkaat.csv")]);
    await startField(page).fill("Ryhmittele asiakkaat.");
    await startField(page).press("Enter");
    const opened = draftsListed(page);
    await page.getByTestId("session-card").first().click(AFTER_ACTION);
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await draftsShown(page, opened);

    arrive();
    await expect(field(page)).toHaveValue("Ryhmittele asiakkaat.");
    await expect(field(page)).toBeEditable();
    await expect(page.getByRole("button", { name: "Lähetä" })).toBeDisabled();
    await field(page).press("Enter");
    expect(sent).toHaveLength(0);

    list();
    await expect(page.getByTestId("chat-attachment-personal-data")).toContainText("asiakkaat.csv");
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["asiakkaat.csv"]);
  });

  test("a draft file shows in an ordinary session also when its listing is slow", async ({ page }) => {
    await page.route("**/api/sessions/*/attachments", async (route) => {
      if (route.request().method() !== "GET") return route.fallback();
      // Longer than a waiting first message waits.
      await new Promise((resolve) => setTimeout(resolve, 5_500));
      await route.fulfill({ status: 200, json: { files: [{ name: "luonnos.pdf", bytes: 19 }] } }).catch(() => {});
    });
    await createSession(page, "Tavallinen sessio");
    await expect(chips(page)).toContainText("luonnos.pdf", { timeout: 15_000 });
  });

  test("a session that never lists the files of a waiting message does not hold it for long", async ({ page }) => {
    const sent = await fakeChat(page);
    await page.route("**/api/sessions/*/attachments", (route) =>
      // Never answered.
      route.request().method() === "GET" ? undefined : route.fallback(),
    );
    await picker(page).setInputFiles([file("ohjelma.exe"), file("kuva.png")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toContainText("kuva.png", {
      timeout: 10_000,
    });
    await expect(field(page)).toBeEditable();
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["kuva.png"]);
  });

  test("files sent at once get the upload time of them all, on the start view and in the session", async ({ page }) => {
    await fakeChat(page);
    await page.evaluate(() => {
      const real = AbortSignal.timeout.bind(AbortSignal);
      const limits: number[] = [];
      Object.assign(window, { __limits: limits });
      AbortSignal.timeout = (ms) => {
        limits.push(ms);
        return real(ms);
      };
    });
    const uploadLimits = () =>
      page.evaluate(() =>
        (window as unknown as { __limits: number[] }).__limits.splice(0).filter((ms) => ms >= 180_000),
      );
    const sized = (name: string, bytes: number) => ({ ...file(name), buffer: Buffer.alloc(bytes) });
    const files = [sized("a.pdf", 1_000_000), sized("b.pdf", 3_000_000)];

    await picker(page).setInputFiles(files);
    await startField(page).fill("Tiivistä muistiot.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    expect(await uploadLimits()).toEqual([uploadTimeoutMs(4_000_000), uploadTimeoutMs(4_000_000)]);

    await answerRecordingChoice(page);
    await expect(page.getByTestId("chat-attach")).toBeEnabled();
    await picker(page).setInputFiles(files);
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toHaveCount(2);
    expect(await uploadLimits()).toEqual([uploadTimeoutMs(4_000_000), uploadTimeoutMs(4_000_000)]);
  });

  test("a Lite user's message that waited in the field still tells that they are not technical", async ({ page }) => {
    await createSession(page, "Toinen sessio");
    await givePages(page, {
      choices: {
        from: null,
        to: {
          alwaysNonTechnical: true,
          models: [],
          efforts: [],
          defaultModel: "",
          model: "",
          effort: "",
          labels: { model: "", effort: "", effortDefault: "", notAllowed: "" },
        },
      },
      alwaysNonTechnical: { from: false, to: true },
    });
    const sent = await fakeChat(page);
    await page.getByTestId("new-session").click();
    await expect(start(page)).toBeVisible();
    await expect(page.getByTestId("chat-background")).toHaveCount(0);
    await picker(page).setInputFiles([file("ohjelma.exe")]);
    await startField(page).fill("Tunnista kuvista viat.");
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
    await answerRecordingChoice(page);
    await expect(field(page)).toHaveValue("Tunnista kuvista viat.");
    // Not a choice of theirs here either, and nothing that outlives the tier.
    await expect(page.getByTestId("chat-pace")).toBeVisible();
    await expect(page.getByTestId("chat-background")).toHaveCount(0);
    expect(await page.evaluate(() => window.localStorage.getItem("gaik-wizard.chat-background"))).toBeNull();

    await page.getByRole("button", { name: "Poista liite: ohjelma.exe" }).click();
    await expect(field(page)).toBeEditable();
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].message.split("\n")[0]).toBe(BACKGROUND_SENTENCES.fi.nonTechnical);
  });
});
