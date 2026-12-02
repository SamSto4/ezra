// Ezra Studio in a real browser, against a fresh throwaway server (see playwright.config.ts).
// Runs in order on one page, like a person using the app. Set SHOTS=<dir> to also save
// screenshots at 1280 and 390 wide.
import { mkdirSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";

const SHOTS = process.env.SHOTS;
const exact = "Buy <b>protein</b> powder & oats  🥣";

test.describe.configure({ mode: "serial" });

let page: Page;
const problems: string[] = [];

/** Only the local test server is reachable: anything else is blocked and reported. */
async function localOnly(p: Page, base: string) {
  p.on("console", (m) => { if (m.type() === "error" && !m.text().includes("net::ERR_FAILED")) problems.push(m.text()); });
  p.on("pageerror", (e) => problems.push(String(e)));
  await p.context().route((url) => !url.href.startsWith(base) && url.protocol !== "data:", (r) => {
    problems.push(`off-host request: ${r.request().url()}`);
    return r.abort();
  });
}

async function tell(text: string, title: string) {
  await page.fill("#tell-ezra", text);
  await page.press("#tell-ezra", "Enter");
  const toast = page.locator(".toast");
  await expect(toast).toContainText(`Added: ${title}`);
  return toast;
}

const titles = () => page.getByTestId("plan-title").allTextContents();

test.beforeAll(async ({ browser, baseURL }) => {
  page = await browser.newPage();
  await localOnly(page, baseURL!);
  const existing = await (await page.request.get("/api/plan?days=366")).json();
  expect(existing.items, "the test server must start with an empty database").toEqual([]);
  if (SHOTS) mkdirSync(SHOTS, { recursive: true });
  await page.goto("/#/home");
  await expect(page.locator("#tell-ezra")).toBeVisible();
});

test.afterAll(async () => { await page.close(); });

test("the launcher's #/home opens Notes & Planner", async () => {
  await expect(page.locator('.tab[aria-current="page"]')).toHaveText("Notes & Planner");
});

test("Tell Ezra adds an item and shows a toast", async () => {
  await tell(exact, exact);
});

test("the list shows the text exactly as entered", async () => {
  await expect.poll(titles).toContain(exact);
  await expect(page.locator(".row b")).toHaveCount(0); // HTML stays text
});

test("an event shows its day and time", async () => {
  await tell("remind me I have the dentist tomorrow at 4 pm", "the dentist");
  const row = page.locator(".row", { hasText: "the dentist" });
  await expect(row.getByTestId("plan-time")).toHaveText("16:00");
});

test("a clash shows in the toast and the banner", async () => {
  const toast = await tell("karate tomorrow 4:30-6pm", "karate");
  await expect(toast).toContainText("Overlaps the dentist");
  await expect(page.locator(".clash-banner")).toContainText("the dentist and karate overlap, 16:30–17:00");
});

test("the week view shows tomorrow's items", async () => {
  const tomorrow = page.getByTestId("week-day").nth(1);
  await expect(tomorrow).toContainText("the dentist");
  await expect(tomorrow).toContainText("karate");
  if (SHOTS) {
    await page.locator(".toast .chip", { hasText: "Close" }).click();
    await page.screenshot({ path: `${SHOTS}/planner-1280.png`, fullPage: true });
    await page.locator(".week").screenshot({ path: `${SHOTS}/week-1280.png` });
  }
});

test("done ticks an item and survives a reload", async () => {
  const row = page.locator(".row", { hasText: exact });
  await row.locator(".check").click();
  await expect(row).toHaveClass(/done/);
  await page.reload();
  await expect(page.locator(".row.done", { hasText: exact })).toHaveCount(1);
});

test("delete removes it, and Undo brings it back", async () => {
  await page.getByRole("button", { name: "Delete karate" }).click();
  await expect(page.locator(".clash-banner")).toHaveCount(0);
  await expect.poll(titles).not.toContain("karate");
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator(".clash-banner")).toBeVisible();
  await expect.poll(titles).toContain("karate");
});

test("Notes: full screen, saved as written, and a dated line goes into the plan", async () => {
  await page.click('.subtabs a[href="#/notes"]');
  await expect(page.locator(".hero-band")).toHaveCount(0); // notes take the whole screen
  await expect(page.getByText("Write your first note with +.")).toBeVisible();
  await page.getByRole("button", { name: "New note" }).click();
  await expect(page.locator("#note-title")).toBeFocused();
  const body = "Questions for the dentist:\n  - <script>alert(1)</script>\n  - cost?\nPhysio Thursday 5pm";
  await page.fill("#note-title", "Health");
  await page.fill("#note-body", body);
  // Saves on its own after a pause; then it's in the list with its preview.
  await expect(page.locator(".nb-meta .caption")).toContainText("Saved");
  await expect(page.getByTestId("note").first()).toContainText("Health");
  const saved = await (await page.request.get("/api/notes")).json();
  expect(saved.map((n: { text: string }) => n.text)).toEqual([body]); // exactly as typed
  expect(await page.locator("#note-body").inputValue()).toBe(body);

  // Ezra's take: the dated line, ready to add; nothing summarised without asking.
  const found = page.getByTestId("ins-found");
  await expect(found).toContainText("Physio");
  await expect(page.getByRole("button", { name: "Summarise" })).toBeEnabled();
  await found.getByRole("button", { name: "Add to planner" }).click();
  await expect(page.locator(".toast")).toContainText("Added to planner: Physio");
  await expect(found).toContainText("In planner");
  await expect(page.getByTestId("note").first()).toContainText("1 in plan");
  if (SHOTS) {
    await page.locator(".toast .chip", { hasText: "Close" }).click();
    await page.screenshot({ path: `${SHOTS}/notes-1280.png` });
  }

  // The plan item links back to its note.
  await page.locator(".nb-top a", { hasText: "Planner" }).click();
  const link = page.locator(".row .note-link", { hasText: "Note: Health" });
  await expect(link).toBeVisible();
  await link.click();
  await expect(page.locator("#note-title")).toHaveValue("Health");
  await page.locator(".nb-top a", { hasText: "Planner" }).click();
  await expect(page.locator("#tell-ezra")).toBeVisible();
});

test("Planner: dates found in notes are offered, and can be skipped", async () => {
  await page.request.post("/api/notes", { headers: { "X-Ezra-Client": "test" },
                                          data: { title: "Errands", text: "Haircut Saturday" } });
  await page.reload();
  const row = page.getByTestId("found-row");
  await expect(row).toContainText("Haircut");
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/planner-found-1280.png`, fullPage: true });
  await row.getByRole("button", { name: "Don't suggest Haircut again" }).click();
  await expect(row).toHaveCount(0);
});

test("tabs switch between the two spaces", async () => {
  await page.locator(".tab", { hasText: "Agents" }).click();
  await expect(page.locator(".sidebar")).toBeVisible();
  await expect(page).toHaveURL(/#\/overview$/);
  await page.waitForTimeout(450); // let the view crossfade finish before a screenshot
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/agents-overview-1280.png` });
  await page.click('.nav a[href="#/agents"]');
  await expect(page.getByRole("heading", { name: "Your agents" })).toBeVisible();
  await page.waitForTimeout(450);
  if (SHOTS) await page.screenshot({ path: `${SHOTS}/agents-board-1280.png` });
  await page.locator(".tab", { hasText: "Notes & Planner" }).click();
  await expect(page.locator("#tell-ezra")).toBeVisible();
});

test("keyboard: Tab reaches the skip link first", async () => {
  await page.reload();
  await expect(page.locator("#tell-ezra")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.locator(".skip")).toBeFocused();
});

test("390 wide: no sideways scrolling, and List/Week toggle", async ({ browser, baseURL }) => {
  const phone = await browser.newPage({ viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, reducedMotion: "reduce" });
  await localOnly(phone, baseURL!);
  await phone.goto("/#/plan");
  await expect(phone.locator(".row").first()).toBeVisible();
  expect(await phone.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);
  if (SHOTS) await phone.screenshot({ path: `${SHOTS}/planner-390.png`, fullPage: true });
  await phone.getByRole("button", { name: "Week" }).click();
  await expect(phone.locator(".week")).toBeVisible();
  await expect(phone.locator(".plan-list")).toBeHidden();
  if (SHOTS) {
    await phone.screenshot({ path: `${SHOTS}/week-390.png`, fullPage: true });
    await phone.goto("/#/notes");
    await expect(phone.getByTestId("note").first()).toBeVisible();
    await phone.screenshot({ path: `${SHOTS}/notes-390.png`, fullPage: true });
    await phone.goto("/#/overview");
    await expect(phone.locator(".sidebar")).toBeVisible();
    await phone.screenshot({ path: `${SHOTS}/agents-390.png`, fullPage: true });
  }
  await phone.close();
});

test("no console errors, CSP violations or off-host requests", async () => {
  expect(problems).toEqual([]);
});
