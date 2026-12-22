import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const key = "a".repeat(64); // Public key for the in-memory fixture.
const sections = ["Overview", "Tasks", "Reminders", "Jobs", "Briefings", "Executions"] as const;
const due = "2026-12-06T13:30";

async function signIn(page: Page) {
  await page.goto("/");
  await page.getByLabel("Dashboard access key").fill(key);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("button", { name: "Refresh", exact: true })).toBeEnabled();
}

async function navigate(page: Page, section: typeof sections[number]) {
  const button = page.getByRole("navigation").getByRole("button", { name: section, exact: true });
  await button.click();
  await expect(button).toHaveAttribute("aria-current", "page");
  await expect(page.getByRole("heading", { name: section, exact: true })).toBeVisible();
}

function responseFor(page: Page, path: string, method = "POST") {
  return page.waitForResponse((response) => new URL(response.url()).pathname === `/api/${path}`
    && response.request().method() === method);
}

test("checks protected reads, rejects a wrong key, persists the session across reload, and revokes it on logout", async ({ page, context }) => {
  expect((await page.request.get("/api/tasks")).status()).toBe(401);
  await page.goto("/");
  await page.getByLabel("Dashboard access key").fill("b".repeat(64));
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("Access key was rejected.");

  await signIn(page);
  const cookie = (await context.cookies()).find((item) => item.name === "jarvis_dashboard_session");
  expect(cookie).toMatchObject({ httpOnly: true, sameSite: "Strict", path: "/api" });
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0]);
  expect((await page.request.get("/api/tasks")).status()).toBe(200);
  await page.reload();
  await expect(page.getByRole("heading", { name: "Overview", exact: true })).toBeVisible();
  await page.route("**/api/session/logout", (route) => route.fulfill({ status: 503, body: "Unavailable" }), { times: 1 });
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("The API returned an unexpected response.");
  expect((await page.request.get("/api/tasks")).status()).toBe(200);
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Dashboard access key")).toBeVisible();
  expect(await context.cookies()).not.toContainEqual(expect.objectContaining({ name: "jarvis_dashboard_session" }));
  // Reinsert the actual previous cookie to distinguish revocation from client-side deletion.
  await context.addCookies([cookie!]);
  expect((await page.request.get("/api/tasks")).status()).toBe(401);
  await page.reload();
  await expect(page.getByLabel("Dashboard access key")).toBeVisible();
});

test("returns to sign-in when another browser session rotates the key", async ({ page, browser }) => {
  await signIn(page);
  const other = await browser.newContext({ baseURL: "http://127.0.0.1:3000" });
  try {
    await signIn(await other.newPage());
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(page.getByRole("main").getByRole("alert")).toHaveText("Your session ended. Sign in again.");
    await expect(page.getByRole("heading", { name: "Overview", exact: true })).toHaveCount(0);
  } finally {
    await other.close();
  }
});

test("validates, creates, reschedules and completes a task; searches and filters the results", async ({ page }) => {
  await signIn(page);
  await navigate(page, "Tasks");
  await page.getByRole("button", { name: "New task" }).click();
  const dialog = page.getByRole("dialog", { name: "New task" });
  const title = dialog.getByLabel("Task title");
  await dialog.getByRole("button", { name: "Create task" }).click();
  await expect(title).toBeFocused(); // Native required-field validation.
  await title.fill("   ");
  const rejected = responseFor(page, "tasks");
  await dialog.getByRole("button", { name: "Create task" }).click();
  expect((await rejected).status()).toBe(400);
  await expect(dialog.getByRole("alert")).toContainText("1–200 printable characters");
  await title.fill("QA synthetic task lifecycle");
  await dialog.getByLabel("Due time · Taipei (optional)").fill(due);
  await dialog.getByRole("button", { name: "Create task" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(page.getByRole("status")).toHaveText("Task created.");
  await page.getByRole("searchbox", { name: "Search" }).fill("SYNTHETIC TASK");
  const row = page.getByRole("row").filter({ hasText: "QA synthetic task lifecycle" });
  await expect(page.getByRole("row").filter({ hasText: "QA baseline task" })).toHaveCount(0);
  await expect(row.locator("time")).toHaveAttribute("datetime", "2026-12-06T05:30:00+00:00");
  await expect(row.locator("time")).toContainText("13:30");

  await row.getByRole("button", { name: /Reschedule/ }).click();
  const reschedule = page.getByRole("dialog", { name: "Reschedule task" });
  const when = reschedule.getByLabel("Scheduled time · Taipei");
  await expect(when).toHaveValue(due);
  await when.fill("2026-12-07T14:15");
  await reschedule.getByRole("button", { name: "Save due time" }).click();
  await expect(page.getByRole("status")).toHaveText("Task rescheduled.");
  await expect(row.locator("time")).toHaveAttribute("datetime", "2026-12-07T06:15:00+00:00");

  await row.getByRole("button", { name: /Complete/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "Mark complete" }).click();
  await expect(page.getByRole("status")).toHaveText("Task completed.");
  await expect(row).toContainText("Completed");
  await expect(row.getByRole("button")).toHaveCount(0);
  await expect(page.getByRole("main")).toBeFocused();
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("open");
  await expect(page.getByText("No tasks match this view.")).toBeVisible();
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("completed");
  await expect(row).toBeVisible();
});

test("rejects a past reminder, schedules and cancels synthetic data, and displays read-only job outcomes", async ({ page }) => {
  await signIn(page);
  await page.getByRole("button", { name: "View reminders" }).click();
  await expect(page.getByRole("heading", { name: "Reminders", exact: true })).toBeVisible();
  await expect(page.getByRole("row").filter({ hasText: "QA running reminder" }).getByRole("button")).toHaveCount(0);
  await page.getByRole("button", { name: "New reminder" }).click();
  const dialog = page.getByRole("dialog", { name: "New reminder" });
  await dialog.getByLabel("Reminder text").fill("QA synthetic reminder lifecycle");
  const when = dialog.getByLabel("Scheduled time · Taipei");
  await when.fill("2026-12-04T13:30");
  await dialog.getByRole("button", { name: "Schedule reminder" }).click();
  await expect(dialog.getByRole("alert")).toContainText("future");
  await when.fill(due);
  const created = responseFor(page, "reminders");
  await dialog.getByRole("button", { name: "Schedule reminder" }).click();
  const response = await created;
  expect(response.status()).toBe(201);
  const { id } = await response.json();
  const row = page.getByRole("row").filter({ hasText: "QA synthetic reminder lifecycle" });
  await expect(row).toContainText("Queued");
  await row.getByRole("button", { name: /Cancel/ }).click();
  await page.getByRole("dialog", { name: "Cancel reminder" }).getByRole("button", { name: "Cancel reminder" }).click();
  await expect(page.getByRole("status")).toHaveText("Reminder canceled.");
  await expect(row).toHaveCount(0);

  await navigate(page, "Overview");
  await page.getByRole("button", { name: "View jobs" }).click();
  const timeline = page.getByRole("list");
  for (const status of ["Queued", "Running", "Completed", "Canceled", "Failed", "Delivery uncertain"]) {
    await expect(timeline.getByText(status, { exact: true }).first()).toBeVisible();
  }
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("delivery_uncertain");
  await expect(timeline.getByRole("listitem")).toHaveCount(1);
  await expect(timeline).toContainText("Delivery could not be confirmed");
  await expect(timeline.getByRole("button")).toHaveCount(0);
  await page.getByRole("combobox", { name: "Status", exact: true }).selectOption("canceled");
  await page.getByRole("searchbox", { name: "Search" }).fill(id);
  await expect(timeline.getByRole("listitem")).toHaveCount(1);
  await expect(timeline).toContainText("Canceled");
});

test("enables, edits and disables the briefing schedule in Taipei time", async ({ page }) => {
  await signIn(page);
  await navigate(page, "Briefings");
  const time = page.getByLabel("Delivery time · Taipei");
  await expect(page.getByText("Disabled", { exact: true })).toBeVisible();
  await time.fill("10:15");
  await page.getByRole("button", { name: "Enable briefing" }).click();
  await expect(page.getByRole("status")).toHaveText("Briefing schedule saved.");
  await expect(page.locator("time")).toHaveAttribute("datetime", "2026-12-05T02:15:00+00:00");
  await time.fill("07:30");
  await page.getByRole("button", { name: "Save schedule" }).click();
  await expect(page.locator("time")).toHaveAttribute("datetime", "2026-12-05T23:30:00+00:00");
  await expect(page.locator("time")).toContainText("07:30");
  await page.getByRole("button", { name: "Disable briefing" }).click();
  await expect(page.getByRole("status")).toHaveText("Briefing disabled.");
  await expect(page.getByText("Disabled", { exact: true })).toBeVisible();
  await expect(page.locator("time")).toHaveCount(0);
});

test("shows session and resource loading, isolates read failures, and recovers on refresh", async ({ page }) => {
  await page.route("**/api/session", async (route) => {
    await expect(page.getByRole("status")).toHaveText("Checking session…");
    await route.continue();
  }, { times: 1 });
  await page.route("**/api/session/login", async (route) => {
    await expect(page.getByRole("button", { name: "Signing in…" })).toBeDisabled();
    await route.continue();
  }, { times: 1 });
  await page.route("**/api/tasks", async (route) => {
    await expect(page.getByRole("button", { name: "Refreshing…" })).toBeDisabled();
    await page.getByRole("navigation").getByRole("button", { name: "Tasks" }).click();
    await expect(page.getByRole("status")).toHaveText("Loading…");
    await route.fulfill({ status: 503, json: { error: "QA database temporarily unavailable." } });
  }, { times: 1 });
  await page.goto("/");
  await page.getByLabel("Dashboard access key").fill(key);
  await page.getByRole("button", { name: "Sign in", exact: true }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveText("QA database temporarily unavailable.");
  await navigate(page, "Overview");
  await expect(page.getByText("Responding", { exact: true })).toBeVisible();
  await page.getByRole("button", { name: "Refresh", exact: true }).click();
  await expect(page.getByRole("main").getByRole("alert")).toHaveCount(0);
  await navigate(page, "Tasks");
  await expect(page.getByText("QA baseline task", { exact: true })).toBeVisible();
});

test("keeps failed edits available to retry and blocks duplicate submissions while saving", async ({ page }) => {
  await signIn(page);
  await navigate(page, "Tasks");
  const trigger = page.getByRole("button", { name: "New task" });
  await trigger.click();
  const dialog = page.getByRole("dialog", { name: "New task" });
  const title = dialog.getByLabel("Task title");
  await title.fill("QA retried task");
  await page.route("**/api/tasks", async (route) => {
    await expect(dialog.getByRole("button", { name: "Saving…" })).toBeDisabled();
    await dialog.press("Escape");
    await expect(dialog).toBeVisible();
    await route.fulfill({ status: 400, json: { error: "Review the task title." } });
  }, { times: 1 });
  await dialog.getByRole("button", { name: "Create task" }).click();
  await expect(dialog.getByRole("alert")).toHaveText("Review the task title.");
  await expect(title).toHaveValue("QA retried task");
  await expect.soft(title).toBeFocused();
  await dialog.getByRole("button", { name: "Create task" }).click();
  await expect(page.getByRole("status")).toHaveText("Task created.");
  await expect(page.getByRole("row").filter({ hasText: "QA retried task" })).toHaveCount(1);
  await expect(trigger).toBeFocused();
});

test("supports keyboard access, meaningful form labels, focus containment and dismissal", async ({ page }) => {
  await page.goto("/");
  await expect(page.getByLabel("Dashboard access key")).toBeVisible();
  await page.keyboard.press("Tab");
  await expect(page.getByLabel("Dashboard access key")).toBeFocused();
  await page.keyboard.type(key);
  await page.keyboard.press("Enter");
  const skip = page.getByRole("link", { name: "Skip to content" });
  await expect(skip).toBeAttached();
  await page.keyboard.press("Tab");
  await expect(skip).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  const tasks = page.getByRole("navigation").getByRole("button", { name: "Tasks" });
  await tasks.focus();
  await page.keyboard.press("Enter");
  const trigger = page.getByRole("button", { name: "New task" });
  await trigger.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "New task" });
  await expect(dialog.getByLabel("Task title")).toBeFocused();
  for (let i = 0; i < 8; i++) {
    await page.keyboard.press("Tab");
    expect(await page.evaluate(() => document.activeElement === document.body
      || Boolean(document.activeElement?.closest("dialog")))).toBe(true);
  }
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(trigger).toBeFocused();
  await page.keyboard.press("Enter");
  await dialog.getByRole("button", { name: "Back" }).click();
  await expect(dialog).toHaveCount(0);
  await expect(trigger).toBeFocused();
});

for (const width of [1440, 768, 390]) {
  test(`renders all sections at ${width}px with no overflow, axe violations or console errors`, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 900 });
    const errors: string[] = [];
    const unexpectedResponses: string[] = [];
    page.on("pageerror", (error) => errors.push(error.message));
    page.on("console", (message) => {
      if (message.type() !== "error") return;
      const url = message.location().url;
      if (url.endsWith("/api/session") && message.text().includes("401")) return;
      errors.push(message.text());
    });
    page.on("response", (response) => {
      const path = new URL(response.url()).pathname;
      if (response.status() >= 400 && !(path === "/api/session" && response.status() === 401)) {
        unexpectedResponses.push(`${response.status()} ${path}`);
      }
    });
    page.on("requestfailed", (request) => {
      const path = new URL(request.url()).pathname;
      if (path.startsWith("/api/")) unexpectedResponses.push(`${request.failure()?.errorText} ${path}`);
    });
    await page.goto("/");
    await expect(page.getByLabel("Dashboard access key")).toBeVisible();
    const favicon = await page.request.get("/favicon.ico");
    expect(favicon.ok()).toBe(true);

    async function audit(name: string) {
      await page.screenshot({ path: info.outputPath(`${width}-${name}.png`), fullPage: name !== "new-task" });
      const result = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
      expect.soft(result.violations.map(({ id, nodes }) => ({ id, elements: nodes.map(({ target }) => target) })), name).toEqual([]);
      expect.soft(await page.evaluate(() => document.documentElement.scrollWidth), name).toBe(width);
      const boundaries = await page.locator("input:visible, select:visible, textarea:visible").evaluateAll((controls) => {
        function luminance(color: string) {
          const [r, g, b] = color.match(/[\d.]+/g)!.map(Number).map((channel) => {
            const value = channel / 255;
            return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
          });
          return 0.2126 * r + 0.7152 * g + 0.0722 * b;
        }
        return controls.map((control) => {
          let surface = control.parentElement!;
          while (getComputedStyle(surface).backgroundColor === "rgba(0, 0, 0, 0)") surface = surface.parentElement!;
          const border = luminance(getComputedStyle(control).borderTopColor);
          const adjacent = luminance(getComputedStyle(surface).backgroundColor);
          return (Math.max(border, adjacent) + 0.05) / (Math.min(border, adjacent) + 0.05);
        });
      });
      for (const ratio of boundaries) expect.soft(ratio, `${name} field boundary contrast`).toBeGreaterThanOrEqual(3);
    }

    await audit("sign-in");
    await page.getByLabel("Dashboard access key").fill(key);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(page.getByRole("button", { name: "Refresh", exact: true })).toBeEnabled();
    for (const section of sections) {
      await navigate(page, section);
      await audit(section.toLowerCase());
      if (section === "Overview") {
        const status = page.getByText("Reachable", { exact: true }).first();
        expect.soft(await status.evaluate((element) => {
          const range = document.createRange();
          range.selectNodeContents(element);
          return range.getClientRects().length;
        }), "Database metric fits on one line").toBe(1);
      }
      if (width === 768 && (section === "Tasks" || section === "Reminders")) {
        const date = page.getByRole("table").locator("time").first();
        expect.soft(await date.evaluate((element) => {
          const range = document.createRange();
          range.selectNodeContents(element);
          return range.getClientRects().length;
        }), `${section} dates fit on one line at tablet width`).toBe(1);
      }
    }
    await navigate(page, "Tasks");
    await page.getByRole("button", { name: "New task" }).click();
    await expect(page.getByRole("dialog")).toBeVisible();
    await audit("new-task");
    expect(errors).toEqual([]);
    expect(unexpectedResponses).toEqual([]);
  });
}

test("reconciles a committed task after response loss and clears signed-out tabs", async ({ page, context }) => {
  await signIn(page);
  await page.route("**/api/health", route => route.fulfill({ status: 503 }));
  await page.reload();
  await expect(page.getByText("Demo · Fictional data")).toBeVisible();
  await navigate(page, "Tasks");
  await page.getByRole("button", { name: "New task" }).click();
  await page.getByLabel("Task title").fill("Check saved receipt");
  await page.route("**/api/tasks", async route => {
    expect((await route.fetch()).status()).toBe(201);
    await route.abort();
  }, { times: 1 });
  await page.getByRole("button", { name: "Create task" }).click();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByRole("main").getByRole("alert")).toContainText("Save outcome uncertain");
  await expect(page.getByText("Check saved receipt")).toHaveCount(1);
  const other = await context.newPage();
  await other.goto("/");
  await other.getByRole("button", { name: "Sign out" }).click();
  await expect(page.getByLabel("Dashboard access key")).toBeVisible();
  await expect(page.getByText("Check saved receipt")).toHaveCount(0);
});

test("displays read-only simulated execution records with explicit mode and integrity badges", async ({ page }) => {
  await signIn(page);
  await navigate(page, "Executions");
  await expect(page.getByRole("status")).toContainText("Simulated execution records · Fictional data · No live dispatch");
  const table = page.getByRole("table");
  await expect(table.getByText("SIM-1")).toBeVisible();
  await expect(table.getByText("sim-run-001")).toBeVisible();
  await expect(table.getByText("Simulated").first()).toBeVisible();
  await expect(table.getByText("Accepted", { exact: true })).toBeVisible();
  await expect(table.getByText("Returned", { exact: true })).toBeVisible();
  await expect(table.getByText("Blocked", { exact: true }).first()).toBeVisible();
  await expect(table.getByText("Pending", { exact: true })).toBeVisible();
  await expect(table.getByText("Verified", { exact: true }).first()).toBeVisible();
  await expect(table.getByText("Mismatch", { exact: true })).toBeVisible();
  await expect(page.getByRole("main").getByRole("button")).toHaveCount(0);
  if (process.env.EXECUTIONS_SCREENSHOT) {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.screenshot({ path: process.env.EXECUTIONS_SCREENSHOT });
  }
});
