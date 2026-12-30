/**
 * The Positions tab's broker-orders panel and per-row stop marker, measured in a
 * browser. jsdom does no layout, so a unit test cannot tell whether the panel fits
 * a phone or the marker survives the card reflow.
 */
import { test, expect, type Page } from "@playwright/test";
import { stubBackend, SIGNED_IN, expectNoHorizontalOverflow } from "./helpers";

const POSITIONS = [
  { id: "t1", symbol: "AMZN", underlying: "AMZN", asset_type: "equity", strategy: "equity", quantity: 12, unrealized_pnl: 10, tracked: true },
  { id: "t2", symbol: "FER", underlying: "FER", asset_type: "equity", strategy: "adopted_untracked", quantity: 337, unrealized_pnl: -4, tracked: true },
];
const BOOK = {
  available: true, source: "refreshed", unprotected_is_reliable: true,
  positions_without_stop: [{ ticker: "FER" }], app_client_id: 2,
  orders: [
    { order_id: 1, symbol: "AMZN", sec_type: "STK", action: "SELL", order_type: "STP", quantity: 12, remaining: 12, stop_price: 243.82, status: "PreSubmitted", is_protective: true, placed_by: "this_app", client_id: 2 },
    { order_id: 2, symbol: "XYZ", sec_type: "STK", action: "BUY", order_type: "LMT", quantity: 5, remaining: 5, limit_price: 10, status: "Submitted", placed_by: "other_api_client", client_id: 7 },
  ],
};

async function open(page: Page, width: number, book: unknown, positions: unknown[] = POSITIONS, exec: unknown = {}) {
  await stubBackend(page, SIGNED_IN);
  await page.route("**/api/paper-trade/positions", (r) => r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ positions }) }));
  await page.route("**/api/portfolio/open-orders", (r) =>
    book === "fail" ? r.fulfill({ status: 500, body: "{}" }) : r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(book) }));
  await page.route("**/api/trade-desk/execution-mode", (r) =>
    exec === "fail" ? r.fulfill({ status: 500, body: "{}" }) : r.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(exec) }));
  await page.setViewportSize({ width, height: 900 });
  await page.goto("/terminal/trade/positions");
  await page.waitForSelector(".order-coverage");
}

for (const width of [390, 1280]) {
  test(`orders panel and stop markers fit at ${width}px`, async ({ page }) => {
    await open(page, width, BOOK);
    const panel = page.locator(".order-coverage");
    await expect(panel).toContainText("1 position with no stop at broker: FER");
    await expect(panel).toContainText("This app");
    await expect(panel).toContainText("Other API client (id 7)");
    await expect(page.locator(".position-stop--unprotected")).toContainText("No stop at broker");
    await expect(page.locator(".position-stop--protected")).toContainText("Stop in place");
    await expectNoHorizontalOverflow(page, width);
    // The sender must be on screen without scrolling the table sideways.
    const who = page.locator('.order-coverage td[data-label="Placed by"]').last();
    const box = await who.boundingBox();
    expect(box && box.x >= 0 && box.x + box.width <= width, "Placed by is visible without scrolling").toBe(true);
  });
}

test("a failed read shows unverified, never a protected stop", async ({ page }) => {
  await open(page, 1280, "fail");
  await expect(page.locator(".order-coverage")).toContainText("unverified");
  await expect(page.locator(".position-stop--protected")).toHaveCount(0);
  await expect(page.locator(".position-stop--unprotected")).toHaveCount(0);
  await expect(page.locator(".position-stop").first()).toContainText("Stop unverified");
});

const HELD = [
  { id: "a", symbol: "MU", asset_type: "equity", spread_type: "equity_long", strategy: "equity", quantity: 12, avg_cost: 800, credit_received: 800, current_price: 700, unrealized_pnl: -1200, mfe_pnl: 389, mae_pnl: -1219, hold_days: 12, trading_mode: "aggressive", tracked: true },
  { id: "b", symbol: "ASML", asset_type: "equity", spread_type: "equity_short", strategy: "equity", quantity: -7, avg_cost: 1300, credit_received: 1300, current_price: 1250, unrealized_pnl: 350, mfe_pnl: 673, mae_pnl: -757, hold_days: 29, trading_mode: "aggressive", tracked: true },
];
const HELD_BOOK = {
  available: true, source: "refreshed", unprotected_is_reliable: true, positions_without_stop: [], app_client_id: 2,
  orders: [
    { order_id: 1, symbol: "MU", sec_type: "STK", action: "SELL", order_type: "STP", quantity: 12, remaining: 12, stop_price: 665, status: "PreSubmitted", is_protective: true, placed_by: "this_app" },
    { order_id: 2, symbol: "MU", sec_type: "STK", action: "SELL", order_type: "LMT", quantity: 12, remaining: 12, limit_price: 1000, status: "Submitted", placed_by: "this_app" },
    { order_id: 3, symbol: "ASML", sec_type: "STK", action: "BUY", order_type: "STP", quantity: 7, remaining: 7, stop_price: 1400, status: "PreSubmitted", is_protective: true, placed_by: "this_app" },
    { order_id: 4, symbol: "ASML", sec_type: "STK", action: "BUY", order_type: "LMT", quantity: 7, remaining: 7, limit_price: 1000, status: "Submitted", placed_by: "this_app" },
  ],
};

for (const width of [390, 1280, 1512]) {
  test(`each position shows its price, stop and side at ${width}px`, async ({ page }) => {
    await open(page, width, HELD_BOOK, HELD);
    if (width === 390) await page.getByRole("button", { name: /Show details for MU/ }).click();
    const row = page.locator(".t-table--cards tbody tr").first();
    await expect(row).toContainText("Long 12");
    await expect(row).toContainText("$700.00");
    await expect(row).toContainText("665.00 / 1,000.00");
    await expect(row).toContainText("stop 5.0% away");
    await expect(row).toContainText("-$1,200");
    await expect(page.locator(".t-table--cards tbody tr").nth(1)).toContainText("Short 7");
    await expect(page.locator(".positions-summary")).toContainText("-$2,320");
    // Labels meant for a phone's stacked rows used to run into the values on a desktop: "SymbolMU".
    const label = await page.locator('.order-coverage td[data-label="Symbol"]').first().evaluate((el) => getComputedStyle(el, "::before").content);
    expect(label).toBe(width === 390 ? '"Symbol"' : "none");
    await expectNoHorizontalOverflow(page, width);
  });
}

test("the close button is on screen without scrolling the table on a laptop", async ({ page }) => {
  await open(page, 1512, HELD_BOOK, HELD);
  const box = (await page.getByRole("button", { name: "Review close MU" }).boundingBox({ timeout: 5000 }))!;
  expect(box.x + box.width).toBeLessThanOrEqual(1512);
});

for (const [exec, says] of [
  [{ mode: "autopilot", broker_writes_enabled: false }, "Trading OFF: no new orders are sent in any mode"],
  [{ mode: "autopilot" }, "Not known whether orders can be sent"],
  ["fail", "Mode could not be read"],
] as const) {
  test(`never says it is trading when it is not known to be: ${says}`, async ({ page }) => {
    await page.addInitScript(() => localStorage.setItem("olbos.flags.trade_desk_v2", "0"));
    await open(page, 1280, HELD_BOOK, HELD, exec);
    await expect(page.locator(".exec-mode-row")).toContainText(says);
    await expect(page.getByText("Auto-executing within guardrails")).toHaveCount(0);
  });
}

test("Autopilot says it is executing only when orders can be sent", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("olbos.flags.trade_desk_v2", "0"));
  await open(page, 1280, HELD_BOOK, HELD, { mode: "autopilot", broker_writes_enabled: true });
  await expect(page.getByText("Auto-executing within guardrails")).toBeVisible();
  await expect(page.getByText(/Trading OFF/)).toHaveCount(0);
});
