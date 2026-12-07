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
