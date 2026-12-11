import { test, expect, type Page } from "@playwright/test";
import { loginAsDev, openAccountMenu, signOutDev } from "./helpers/auth";
import { resetMockSessions } from "./helpers/mock";
import { hydrated } from "./helpers/session";

/**
 * The user's own API key of a model provider, from the account menu. In the mock
 * store these runs use, a key of the right form is taken without asking its
 * provider (lib/own-key-check.ts), so the keys here are made up; with no
 * wizard_api every provider can be chosen (getAgentHarnesses).
 */

// Saving is a server action: on a busy dev server it takes a few seconds.
const AFTER_ACTION = { timeout: 20_000 };
const KEY = "sk-ant-api03-e2e-made-up-key-0000000000000000wxyz";

const dialog = (page: Page) => page.getByTestId("own-key-dialog");
const inUse = (page: Page) => page.locator('[data-testid="own-key-in-use"]:visible');

async function openDialog(page: Page) {
  const menu = await openAccountMenu(page);
  await menu.getByTestId("own-key-open").click();
  await expect(dialog(page)).toBeVisible();
}

async function saveKey(page: Page, key: string) {
  await dialog(page).getByTestId("own-key-input").fill(key);
  await dialog(page).getByRole("button", { name: "Tallenna" }).click();
}

test.beforeEach(async ({ request }) => {
  await resetMockSessions(request);
});

test.describe("the own API key", () => {
  test("is set, shown by its end only, and removed from the account menu", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await expect(inUse(page)).toHaveCount(0);

    await openDialog(page);
    await expect(dialog(page).getByRole("heading", { name: "Oma API-avain" })).toBeVisible();
    // Anthropic is chosen until the user picks another provider.
    await expect(dialog(page).getByTestId("own-key-provider-anthropic")).toBeChecked();
    // Nothing typed, nothing to save; the field has the cursor.
    await expect(dialog(page).getByRole("button", { name: "Tallenna" })).toBeDisabled();
    await expect(dialog(page).getByTestId("own-key-input")).toBeFocused();
    await expect(dialog(page).getByTestId("own-key-input")).toHaveAttribute("type", "password");

    // A key of the wrong form is refused, and stays in the field to be corrected.
    await saveKey(page, "sk-proj-not-an-anthropic-key-0000000000");
    await expect(dialog(page).getByRole("alert")).toContainText(
      "Tämä ei ole palveluntarjoajan Anthropic API-avain",
      AFTER_ACTION,
    );
    await expect(dialog(page).getByTestId("own-key-input")).toHaveValue("sk-proj-not-an-anthropic-key-0000000000");

    await saveKey(page, KEY);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    // The account row says the key is in use, and the focus is back on it.
    await expect(inUse(page)).toHaveCount(1, AFTER_ACTION);
    const account = page.locator('[data-testid="account-menu"]:visible');
    await expect(account).toHaveAccessibleName(/Oma API-avain käytössä \(Anthropic\)/);
    await expect(account).toBeFocused();
    // The page holds the key's end, never the key.
    expect(await page.content()).not.toContain(KEY);
    const menu = await openAccountMenu(page);
    await expect(menu.getByTestId("own-key-open")).toContainText("••••wxyz");

    await menu.getByTestId("own-key-open").click();
    await expect(dialog(page).getByTestId("own-key-current")).toContainText("Anthropic, avain ••••wxyz");
    await expect(dialog(page).getByText("Uusi avain")).toBeVisible();
    // The field has the focus, not Remove, which an Enter would press.
    await expect(dialog(page).getByTestId("own-key-input")).toBeFocused();
    await dialog(page).getByRole("button", { name: "Poista avain" }).click();
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    await expect(inUse(page)).toHaveCount(0, AFTER_ACTION);
  });

  test("lasts over a reload and leaves with the sign-in", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await saveKey(page, KEY);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);

    await page.reload();
    await expect(inUse(page)).toHaveCount(1);
    const cookie = (await page.context().cookies()).find((c) => c.name === "wizard_anthropic_key");
    expect(cookie?.httpOnly).toBe(true);
    expect(cookie?.value).not.toContain("sk-ant");

    await signOutDev(page);
    expect((await page.context().cookies()).some((c) => c.name === "wizard_anthropic_key")).toBe(false);
    await loginAsDev(page);
    await expect(inUse(page)).toHaveCount(0);
  });

  test("Esc closes the dialog and keeps nothing", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await dialog(page).getByTestId("own-key-input").fill(KEY);
    await page.keyboard.press("Escape");
    await expect(dialog(page)).toBeHidden();
    await expect(page.locator('[data-testid="account-menu"]:visible')).toBeFocused();
    await page.reload();
    await expect(inUse(page)).toHaveCount(0);
  });
});

test.describe("another provider's key", () => {
  const OPENAI = "sk-proj-e2e-made-up-key-00000000000000000abcd";

  test("is kept with its model, and the menu shows that provider", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await dialog(page).getByText("OpenAI", { exact: true }).click();
    // Each tile is a radio named for its provider.
    await expect(dialog(page).getByRole("radio", { name: "OpenAI", exact: true })).toBeChecked();
    // Its own key form, its default model, and what other models mean for the wizard.
    await expect(dialog(page).getByTestId("own-key-input")).toHaveAttribute("placeholder", "sk-…");
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("gpt-6.2-sol");
    await expect(dialog(page).getByTestId("own-key-other-models")).toBeVisible();
    // Claude Code runs Anthropic's models only, so OpenAI's run on OpenCode.
    await expect(dialog(page).getByTestId("own-key-harness-opencode")).toBeChecked();

    // A model is picked from the provider's list, not typed.
    await dialog(page).getByTestId("own-key-model-menu").click();
    await dialog(page).getByRole("menuitemradio", { name: "GPT-6.1 Terra" }).click();
    await expect(dialog(page).getByTestId("own-key-model-options")).toHaveCount(0);
    await saveKey(page, OPENAI);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    await expect(page.locator('[data-testid="account-menu"]:visible')).toHaveAccessibleName(
      /Oma API-avain käytössä \(OpenAI\)/,
      AFTER_ACTION,
    );

    await openDialog(page);
    await expect(dialog(page).getByTestId("own-key-current")).toContainText("OpenAI, avain ••••abcd");
    // The provider and model in use are where the form starts.
    await expect(dialog(page).getByTestId("own-key-provider-openai")).toBeChecked();
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("gpt-6.1-terra");
  });

  test("Azure OpenAI asks for its resource before anything is saved", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await dialog(page).getByText("Azure OpenAI", { exact: true }).click();
    await dialog(page).getByTestId("own-key-input").fill("a".repeat(32));
    await expect(dialog(page).getByRole("button", { name: "Tallenna" })).toBeDisabled();
    await expect(dialog(page).getByText("Deployment (valinnainen)")).toBeVisible();
    await dialog(page).getByTestId("own-key-resource").fill("my-resource");
    await saveKey(page, "a".repeat(32));
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
  });

  test("CSC Aitta takes a token and says what data it forbids", async ({ page }) => {
    // A made-up token of an Aitta token's shape (a JWT); never a real one.
    const token = "eyJ" + "a".repeat(60) + "." + "b".repeat(1100) + "." + "c".repeat(500) + "wxyz";
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await expect(dialog(page).getByTestId("own-key-aitta-data")).toHaveCount(0);
    await dialog(page).getByText("CSC Aitta", { exact: true }).click();
    await expect(dialog(page).getByTestId("own-key-aitta-data")).toBeVisible();
    await expect(dialog(page).getByTestId("own-key-harness-opencode")).toBeChecked();
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("openai/gpt-oss-120b");
    await saveKey(page, token);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    await openDialog(page);
    await expect(dialog(page).getByTestId("own-key-current")).toContainText("CSC Aitta, avain ••••wxyz");
  });

  test("Claude Code takes the choice back to Anthropic", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    // Haiku 5.5, the model the wizard is made on, is where an Anthropic key starts.
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("claude-haiku-5-5");
    await expect(dialog(page).getByTestId("own-key-model-menu")).toContainText("Suositeltu");
    await dialog(page).getByText("Google", { exact: true }).click();
    await expect(dialog(page).getByTestId("own-key-harness-opencode")).toBeChecked();
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("gemini-4-hydrogen");

    await dialog(page).getByText("Claude Code", { exact: true }).click();
    await expect(dialog(page).getByTestId("own-key-provider-anthropic")).toBeChecked();
    await expect(dialog(page).getByTestId("own-key-model")).toHaveValue("claude-haiku-5-5");
    // The others stay choosable, dimmed: they run on OpenCode.
    await expect(dialog(page).locator('label[data-dimmed="true"]')).toHaveCount(9);
  });

  test("an Anthropic key can run on OpenCode", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await openDialog(page);
    await expect(dialog(page).getByTestId("own-key-harness-claude-code")).toBeChecked();
    await dialog(page).getByText("OpenCode", { exact: true }).click();
    await saveKey(page, KEY);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    await openDialog(page);
    await expect(dialog(page).getByTestId("own-key-harness-opencode")).toBeChecked();
  });
});

test.describe("the own API key on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test("opens over the drawer, inside the window, and the drawer stays", async ({ page }) => {
    await loginAsDev(page);
    await hydrated(page);
    await page.getByTestId("sidebar-open").click();
    await openDialog(page);
    const box = (await dialog(page).boundingBox())!;
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual(390);
    expect(box.y + box.height).toBeLessThanOrEqual(844);

    await saveKey(page, KEY);
    await expect(dialog(page)).toBeHidden(AFTER_ACTION);
    await expect(page.getByTestId("sidebar")).toBeVisible();
    await expect(inUse(page)).toHaveCount(1, AFTER_ACTION);
  });
});
