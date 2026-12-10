import { test, expect, type Page } from "@playwright/test";
import { loginAsDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { createSession } from "./helpers/session";

/**
 * Files attached to a chat message (lib/chat-attachments.ts): each goes to the
 * session as it is picked, shows as a chip above the field, and goes with the
 * next message by the name the upload gave it. Without wizard_api the upload
 * route only checks the file's type, which is what these tests rely on.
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

const file = (name: string) => ({
  name,
  mimeType: "application/octet-stream",
  buffer: Buffer.from("not a real document"),
});
/** The session's files no message took yet, and the removals the field asks for. */
async function fakeDrafts(page: Page, files: { name: string; bytes: number }[], removeStatus = 204) {
  const removed: { url: string; body: unknown }[] = [];
  await page.route("**/api/sessions/*/attachments", (route) => {
    const req = route.request();
    if (req.method() === "GET") {
      return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ files }) });
    }
    if (req.method() === "DELETE") {
      removed.push({ url: req.url(), body: req.postDataJSON() });
      return route.fulfill({ status: removeStatus });
    }
    return route.continue();
  });
  return removed;
}

const picker = (page: Page) => page.getByTestId("chat-attach-input");
const chips = (page: Page) => page.getByTestId("chat-attachment");
const field = (page: Page) => page.locator('textarea[name="message"]');

test.describe("files attached to a chat message", () => {
  test.use({ viewport: { width: 1440, height: 900 } });

  test.beforeEach(async ({ page, request }) => {
    await resetMockSessions(request);
    await loginAsDev(page);
    await page.goto("/");
    await createSession(page, `liitteet ${Date.now()}`);
  });

  test("a picked file goes with the message and shows under it", async ({ page }) => {
    const sent = await fakeChat(page);
    await expect(page.getByTestId("chat-attach")).toBeVisible();

    await picker(page).setInputFiles([file("raportti.docx")]);
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toHaveAttribute("data-state", "ready");
    await expect(page.getByTestId("chat-attachments")).toContainText("henkilötietoja");

    // Files alone are a message: it asks the wizard to look at them.
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["raportti.docx"]);
    expect(sent[0].message).toContain("Katso liitteet.");

    await expect(chips(page)).toHaveCount(0);
    const shown = page.locator('[data-testid="chat-message"][data-role="user"]').last();
    await expect(shown.getByTestId("chat-message-attachments")).toContainText("raportti.docx");
  });

  test("a refused file says why and does not go with the message", async ({ page }) => {
    const sent = await fakeChat(page);

    await picker(page).setInputFiles([file("ohjelma.exe"), file("kuva.png")]);
    await expect(chips(page)).toHaveCount(2);
    await expect(page.locator('[data-testid="chat-attachment"][data-state="failed"]')).toContainText("ohjelma.exe");
    await expect(page.getByTestId("chat-attachment-error")).toContainText("ohjelma.exe");

    await field(page).fill("Mitä kuvassa on?");
    await field(page).press("Enter");
    await expect.poll(() => sent.length).toBe(1);
    expect(sent[0].attachments).toEqual(["kuva.png"]);
    // The refused one stays, to be taken off.
    await expect(chips(page)).toHaveCount(1);
    await page.getByRole("button", { name: "Poista liite: ohjelma.exe" }).click();
    await expect(chips(page)).toHaveCount(0);
  });

  test("the files no message took come back after a reload, and one taken off is named in the body", async ({
    page,
  }) => {
    const removed = await fakeDrafts(page, [{ name: "muistio.pdf", bytes: 3 }]);
    await page.reload();
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toHaveAttribute("data-state", "ready");
    await expect(chips(page).first()).toContainText("muistio.pdf");

    await page.getByRole("button", { name: "Poista liite: muistio.pdf" }).click();
    await expect(chips(page)).toHaveCount(0);
    await expect.poll(() => removed.length).toBe(1);
    // A request's path is logged: the name is never in it.
    expect(removed[0].url).toMatch(/\/attachments$/);
    expect(removed[0].body).toEqual({ name: "muistio.pdf" });
  });

  test("a file the session could not take off comes back, with the reason", async ({ page }) => {
    const removed = await fakeDrafts(page, [{ name: "muistio.pdf", bytes: 3 }], 502);
    await page.reload();
    await expect(chips(page)).toHaveCount(1);

    await page.getByRole("button", { name: "Poista liite: muistio.pdf" }).click();
    await expect.poll(() => removed.length).toBe(1);
    // Still the session's, so still the next message's: the field says so.
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toContainText("muistio.pdf");
    await expect(page.getByText("Liitettä ei saatu poistettua. Yritä uudelleen.")).toBeVisible();
  });

  test("a file another tab sent leaves the field when taken off here", async ({ page }) => {
    const removed = await fakeDrafts(page, [{ name: "muistio.pdf", bytes: 3 }], 409);
    await page.reload();
    await expect(chips(page)).toHaveCount(1);

    await page.getByRole("button", { name: "Poista liite: muistio.pdf" }).click();
    await expect.poll(() => removed.length).toBe(1);
    // A message took it: this field must not send it again, and there is nothing to retry.
    await expect(chips(page)).toHaveCount(0);
    await expect(page.getByText("Liitettä ei saatu poistettua. Yritä uudelleen.")).toHaveCount(0);
  });

  test("a message's files keep their places until the wizard takes them, and come back if it never does", async ({
    page,
  }) => {
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    await page.route("**/api/sessions/*/chat", async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      await held;
      // The wizard is answering a message sent elsewhere.
      return route.fulfill({ status: 409, contentType: "application/json", body: JSON.stringify({ error: "busy" }) });
    });
    await picker(page).setInputFiles(["a", "b", "c", "d", "e"].map((n) => file(`${n}.txt`)));
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toHaveCount(5);

    await field(page).fill("Katso nämä");
    await field(page).press("Enter");
    await expect(chips(page)).toHaveCount(0);
    // The five on their way still fill the message: no sixth meanwhile.
    await expect(page.getByTestId("chat-attach")).toBeDisabled();

    release();
    await expect(chips(page)).toHaveCount(5);
    await expect(page.getByTestId("chat-attach")).toBeDisabled();
  });

  test("a file the session no longer holds stays out, and the others come back", async ({ page }) => {
    const drafts: { name: string; bytes: number }[] = [];
    await fakeDrafts(page, drafts);
    await page.route("**/api/sessions/*/chat", (route) => {
      if (route.request().method() !== "POST") return route.continue();
      return route.fulfill({
        status: 422,
        contentType: "application/json",
        body: JSON.stringify({ error: "attachment_missing" }),
      });
    });
    await picker(page).setInputFiles([file("a.txt"), file("b.txt")]);
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toHaveCount(2);
    // a.txt is gone from the session; b.txt is still there.
    drafts.push({ name: "b.txt", bytes: 19 });

    await field(page).fill("Katso nämä");
    await field(page).press("Enter");
    await expect(chips(page)).toHaveCount(1);
    await expect(chips(page).first()).toContainText("b.txt");
  });

  test("files alone fill the send button, and the reason a file was refused is read out", async ({ page }) => {
    const send = page.locator('form:has(textarea[name="message"]) button[type="submit"]');
    await expect(send).toHaveAttribute("data-empty", "true");
    // The live region is there before anything is attached: one put in with its
    // text already in it is often not read out.
    const status = page.getByTestId("chat-attachments").getByRole("status");
    await expect(status).toHaveCount(1);
    await expect(status).toBeEmpty();

    await picker(page).setInputFiles([file("ohjelma.exe")]);
    await expect(status).toContainText("ohjelma.exe");
    // A refused file is nothing to send.
    await expect(send).toHaveAttribute("data-empty", "true");

    await picker(page).setInputFiles([file("raportti.docx")]);
    await expect(page.locator('[data-testid="chat-attachment"][data-state="ready"]')).toHaveCount(1);
    await expect(send).not.toHaveAttribute("data-empty", /.*/);
  });

  test("a chip shows the name the session keeps the file under", async ({ page }) => {
    await page.route("**/api/sessions/*/attachments", (route) =>
      route.request().method() === "POST"
        ? route.fulfill({
            status: 201,
            contentType: "application/json",
            body: JSON.stringify({ name: "budjetti (v2)-2.docx", bytes: 19, kind: "docx", metadata_removed: [] }),
          })
        : route.continue(),
    );
    await picker(page).setInputFiles([file("budjetti [v2].docx")]);
    await expect(chips(page).first()).toHaveAttribute("data-state", "ready");
    await expect(chips(page).first()).toContainText("budjetti (v2)-2.docx");
    await expect(page.getByRole("button", { name: "Poista liite: budjetti (v2)-2.docx" })).toBeVisible();
  });

  test("a message takes at most five files", async ({ page }) => {
    await picker(page).setInputFiles(["a", "b", "c", "d", "e", "f"].map((n) => file(`${n}.txt`)));
    await expect(chips(page)).toHaveCount(5);
    await expect(page.getByTestId("chat-attachments")).toContainText("enintään 5");
    await expect(page.getByTestId("chat-attach")).toBeDisabled();

    await page.getByRole("button", { name: "Poista liite: a.txt" }).click();
    await expect(chips(page)).toHaveCount(4);
    await expect(page.getByTestId("chat-attach")).toBeEnabled();
  });
});
