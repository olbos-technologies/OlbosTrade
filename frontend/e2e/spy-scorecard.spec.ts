/**
 * The SPY scorecard on the Performance page, in a real browser (jsdom does no layout).
 */
import { test, expect, type Page } from "@playwright/test";
import { stubBackend, SIGNED_IN, expectNoHorizontalOverflow } from "./helpers";

const curve = Array.from({ length: 38 }, (_, i) => ({
  day: new Date(Date.UTC(2026, 10, 2 + i)).toISOString().slice(0, 10),
  desk: Math.round(Math.sin(i / 4) * 900 - i * 25), spy: Math.round(i * 95 + Math.cos(i / 3) * 500 - 500),
}));
const CARD = {
  status: "too_early", base: 125000, first_day: curve[0].day, last_day: curve[37].day, sessions: 38, sessions_missing: 2, sessions_behind: 0,
  frozen_days: [], jump_days: [], closed_trades: 41, min_sessions: 60, min_closed_trades: 30,
  desk: { profit: -755, return_pct: -0.6, worst_fall_pct: 1.9 }, spy: { profit: 3480, return_pct: 2.78, worst_fall_pct: 1.1 }, lead: -4235, interest_up_to: 4315, curve,
};

async function open(page: Page, width: number, body: unknown, status = 200) {
  await stubBackend(page, SIGNED_IN);
  await page.route("**/api/analytics/by-mode", (r) => r.fulfill({ json: { total_trades: 0, modes: {} } }));
  await page.route("**/api/analytics/spy-scorecard", (r) => r.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) }));
  await page.setViewportSize({ width, height: 900 });
  await page.goto("/terminal/analytics");
}

for (const width of [320, 390, 1280]) {
  test(`the scorecard shows both sides and fits at ${width}px`, async ({ page }) => {
    await open(page, width, CARD);
    await expect(page.getByText("Too early to tell")).toBeVisible();
    await expect(page.getByText("So far 38 trading days (60 needed) and 41 closed trades (30 needed).")).toBeVisible();
    await expect(page.getByText("-$755", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("+$3,480", { exact: true }).first()).toBeVisible();
    await expect(page.getByText("behind SPY", { exact: true })).toBeVisible();
    await expect(page.getByText(/2 trading day\(s\) were not measured/)).toBeVisible();
    await expect(page.getByText(/Up to \$4,315 of the .* result could be interest/)).toBeVisible();
    await expect(page.locator(".recharts-line-curve")).toHaveCount(2);
    await expectNoHorizontalOverflow(page, width);
  });
}

for (const [name, body, status] of [["a failed read", {}, 503], ["an unknown answer", {}, 200]] as const) {
  test(`${name} shows no result`, async ({ page }) => {
    await open(page, 1280, body, status);
    await expect(page.getByText(/No result is shown/)).toBeVisible();
    await expect(page.locator(".recharts-line-curve")).toHaveCount(0);
    await expect(page.getByText(/Behind SPY|Ahead of SPY/)).toHaveCount(0);
  });
}

test("a jump in the account withholds the verdict and names the day", async ({ page }) => {
  await open(page, 1280, { ...CARD, status: "unreliable", jump_days: ["2026-11-16"] });
  await expect(page.getByText("No verdict")).toBeVisible();
  await expect(page.getByText(/jumped on Nov 16/)).toBeVisible();
});

test("another user does not see the operator's account", async ({ page }) => {
  await open(page, 1280, { detail: "This is the operator's account" }, 403);
  await expect(page.getByText(/could not reach the analytics API|NO TRADE DATA|SYSTEM RECOMMENDATION/i).first()).toBeVisible();
  await expect(page.getByText(/against SPY/)).toHaveCount(0);
});
