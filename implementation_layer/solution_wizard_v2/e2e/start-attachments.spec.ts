import { test, expect, type Page } from "@playwright/test";
import { DEV_USERS, loginAsDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { answerRecordingChoice, hydrated } from "./helpers/session";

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

/** The session's files no message took yet, as wizard_api would list them; uploads pass. */
async function fakeDrafts(page: Page, files: { name: string; bytes: number }[]) {
  await page.route("**/api/sessions/*/attachments", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ files }) })
      : route.continue(),
  );
}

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
    await startField(page).press("Enter");
    await page.waitForURL(/\/sessions\/[^/]+$/, AFTER_ACTION);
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
    const refused = page.locator('[data-testid="chat-attachment"][data-state="failed"]');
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
});
