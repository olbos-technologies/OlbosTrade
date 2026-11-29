/**
 * The charting library's logo is off on every chart; its licence attribution is shown by the terminal shell instead
 * (status bar, and the navigation menu, which is the phone's menu). In a real browser because the logo is drawn into the
 * chart's own DOM and the status bar's visibility depends on the screen size.
 */
import { test, expect, type Page } from "@playwright/test";
import { stubBackend } from "./helpers";

const reply = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });
const START = Date.parse("2026-08-14T13:30:00Z");
const bars = Array.from({ length: 60 }, (_, i) => ({
  timestamp: new Date(START + i * 15 * 60_000).toISOString(), open: 340 + Math.sin(i / 5), high: 342 + Math.sin(i / 5), low: 338 + Math.sin(i / 5), close: 341 + Math.sin(i / 4), volume: 1_000_000,
}));

async function open(page: Page, width: number, height: number, path = "/terminal/markets/chart?symbol=AAPL") {
  await stubBackend(page);
  await page.route("**/api/**", (r) => r.fulfill(r.request().url().includes("/api/auth/status")
    ? reply({ auth_enabled: false, authenticated: false, user: null })
    : { status: 503, contentType: "application/json", body: "{}" }));
  await page.route("**/api/equity/chart/**", (r) => r.fulfill(reply({ bars, range: "5d", range_clamped: false, period: "5d" })));
  await page.route("**/api/market/snapshot/**", (r) => r.fulfill(reply({ last_close: 341, prev_close: 340, change_pct: 0.3 })));
  await page.setViewportSize({ width, height });
  await page.goto(path);
  await expect(page.locator(".candlestick-chart").first()).toBeVisible();
}

const credit = (page: Page) => page.getByTestId("chart-credit");

test("no chart draws the library's own logo (the Chart page)", async ({ page }) => {
  await open(page, 1440, 900);
  await expect(page.locator(".candlestick-chart canvas").first()).toBeVisible();
  await expect(page.locator(".candlestick-chart a[href*='tradingview.com']")).toHaveCount(0);
  await expect(page.locator(".candlestick-chart #tv-attr-logo")).toHaveCount(0);
});

test("no chart draws the library's own logo (Multi-timeframe)", async ({ page }) => {
  await open(page, 1440, 900, "/terminal/markets/multi?symbol=AAPL");
  await expect(page.locator(".candlestick-chart canvas").first()).toBeVisible();
  await expect(page.locator(".candlestick-chart a[href*='tradingview.com']")).toHaveCount(0);
});

test("desktop: the credit is in the status bar and the sidebar, links to TradingView, and names the library", async ({ page }) => {
  await open(page, 1440, 900);
  const status = page.locator(".instrument-status").getByTestId("chart-credit");
  await expect(status).toBeVisible();
  await expect(status).toHaveAttribute("href", "https://www.tradingview.com/");
  await expect(status).toContainText("TradingView Lightweight Charts");
  expect(await status.getAttribute("title")).toContain("Apache License 2.0");
  await expect(credit(page)).toHaveCount(2);
});

test("phone: the status bar is hidden, so the credit is reachable from the menu", async ({ page }) => {
  await open(page, 390, 844);
  await expect(page.locator(".instrument-status")).toBeHidden();
  await page.getByRole("button", { name: "More", exact: true }).click();
  const menu = credit(page).filter({ visible: true });
  await expect(menu.first()).toBeVisible();
  await expect(menu.first()).toHaveAttribute("href", "https://www.tradingview.com/");
});
