import { expect, test, type Page } from "@playwright/test";
import { SIGNED_IN, expectNoHorizontalOverflow } from "./helpers";
import { bars } from "./workspaceMocks";

/**
 * Smallest text allowed in the signed-in terminal: 11px for labels, table headers and chart labels, 12px for everything a
 * person reads or acts on (buttons, inputs, table cells, paragraphs). Measured in the browser, because sizes come from inline
 * styles, stylesheets and inheritance together. Synthetic data only; nothing is ever sent.
 */
const POSITIONS = [
  { id: "a", symbol: "MSFT", asset_type: "equity", spread_type: "equity_long", strategy: "momentum", tracked: true, quantity: 36, avg_cost: 1516.18, unrealized_pnl: 12300.55 },
  { id: "b", symbol: "QQQ", asset_type: "equity", spread_type: "equity_long", strategy: "trend", tracked: true, quantity: 8, avg_cost: 436.8, unrealized_pnl: -30 },
];
const DATA: Record<string, unknown> = {
  "/api/auth/status": SIGNED_IN,
  "/api/auth/me": { user: { ...SIGNED_IN.user, created_at: "2026-01-01T00:00:00Z" } },
  "/api/auth/sessions": { sessions: [] },
  "/api/trade-desk/execution-mode": { mode: "manual", persistence: "confirmed" },
  "/api/trade-desk/kill-switch": { engaged: false },
  "/api/risk/kill-switch/status": { active: false },
  "/api/market/broker": { broker: "ibkr", paper_mode: true, status: "connected" },
  "/api/trade-desk/pending": { pending: [] },
  "/api/dashboard/summary": { total_equity: 124532.88, total_pnl: 225, day_pnl: 40 },
  "/api/paper-trade/portfolio": { portfolio: { account_value: 124532.88, buying_power: 45210.12 } },
  "/api/paper-trade/positions": { positions: POSITIONS },
  "/api/paper-trade/history": { trades: [] },
  "/api/guardrails/status": { trading_allowed: true },
  "/api/risk/portfolio-state": { state: { account_value: 124532.88, daily_pnl: -125, open_positions: 2, daily_loss_pct: 0.005, max_daily_loss_pct: 0.02 } },
  "/api/portfolio/open-orders": { available: true, source: "refreshed", unprotected_is_reliable: true, positions_without_stop: [{ ticker: "QQQ" }], orders: [] },
  "/api/equity/signals": { signals: [{ id: "s", ticker: "MSFT", action: "BUY", confidence: 0.81, orderflow_score: 0.3, iv_overlay_boost: 0.1, earnings_gated: false, reasons: ["Demo momentum"], generated_at: "2026-10-27T15:00:00Z", trade_plan: { entry_price: 524.51, stop_price: 510, target_price: 560, shares: 10 } }] },
  "/api/mode/current": { mode: "aggressive", max_concurrent: 3 },
  "/api/mode/all": { aggressive: { min_confidence: 0.7, is_active: true } },
  "/api/trade-desk/capacity": { effective_cap: 3, open_positions: 2 },
  "/api/journal/entries": { entries: [] },
  "/api/journal/analytics/tags": { tag_performance: [] },
  "/api/journal/analytics/mistakes": { mistakes: {} },
  "/api/analytics/by-mode": { total_trades: 0, modes: {} },
  "/api/analytics/signal-score-impact": {},
};

async function open(page: Page, route: string, width: number) {
  await page.route("**/api/**", (r) => {
    const path = new URL(r.request().url()).pathname;
    if (r.request().method() !== "GET") return r.fulfill({ status: 503, json: {} });
    const value = path.startsWith("/api/market/snapshot/") ? { last_close: 524.51, change_pct: 1.24 }
      : path.startsWith("/api/equity/chart/") ? { bars: bars("MSFT") } : DATA[path];
    return r.fulfill({ status: value === undefined ? 503 : 200, json: value ?? {} });
  });
  await page.setViewportSize({ width, height: 1000 });
  await page.goto("/terminal/" + route);
  await expect(page.locator("main").first()).toBeVisible();
  await page.waitForTimeout(500);
}

const ROUTES = [
  "dashboard", "trade/overview", "trade/positions", "trade/copilot", "trade/equity", "trade/options", "trade/orders", "trade/execution", "trade/settings",
  "paper", "equity", "markets/chart?symbol=MSFT", "markets/watchlists", "markets/workspace?symbol=NVDA", "risk/heat", "risk/rules", "journal", "analytics",
  "backtest", "scan", "lab/scenario", "lab/strategy", "lab/market", "lab/intel", "lab/models", "system/broker", "system/market", "system/quality", "system/claims",
  "account/profile", "account/brokers", "account/sessions", "strat/cards", "strat/health", "strat/calendar", "strat/builder", "strat/alerts", "strat/research",
  "strat/alpha-edge", "strat/signal-history", "options/signals", "options/chain", "options/income", "options/flow", "crypto/signals",
];

for (const width of [390, 1440]) for (const route of ROUTES) {
  test(`text floor ${route} ${width}`, async ({ page }) => {
    await open(page, route, width);
    const { seen, small } = await page.evaluate(() => {
      const found = new Set<string>();
      let count = 0;
      const walk = document.createTreeWalker(document.querySelector(".app-shell")!, NodeFilter.SHOW_TEXT);
      for (let n = walk.nextNode(); n; n = walk.nextNode()) {
        const text = n.textContent!.trim(), el = n.parentElement!;
        if (!text || el.closest("style, script, option, [aria-hidden='true']")) continue;
        const box = el.getBoundingClientRect(), css = getComputedStyle(el);
        if (!box.width || !box.height || css.visibility === "hidden") continue;
        count++;
        // A label or badge inside a cell or button stays a label; the cell's or button's own text is reading text.
        const reading = el.matches("button, td, input, select, textarea, p, li, a");
        if (parseFloat(css.fontSize) < (reading ? 12 : 11)) found.add(`${css.fontSize} <${el.tagName.toLowerCase()} class="${el.getAttribute("class") ?? ""}"> ${text.slice(0, 40)}`);
      }
      return { seen: count, small: [...found] };
    });
    expect(seen, "the page rendered no text, so nothing was measured").toBeGreaterThan(20);
    expect(small).toEqual([]);
    await expectNoHorizontalOverflow(page, width);
  });
}

test("larger text keeps the kill switch beside the desk status at 1440px, and the phone status row on screen", async ({ page }) => {
  await open(page, "trade/positions", 1440);
  const chip = (await page.locator(".instrument-rail .instrument-chip").first().boundingBox())!;
  const kill = (await page.locator(".instrument-rail-kill").boundingBox())!;
  expect(kill.y, "the kill switch moved to a second row").toBeLessThan(chip.y + chip.height);
  await open(page, "dashboard", 390);
  const more = (await page.getByRole("button", { name: /\+\d+ OK|other statuses|nominal/i }).first().boundingBox())!;
  expect(more.x + more.width).toBeLessThanOrEqual(390);
  const row = page.getByRole("region", { name: "Capital-at-risk status" });
  await expect(row.getByText("TRADING", { exact: true })).toBeVisible();
  for (const alert of await row.locator(":scope > div").all()) {
    const box = (await alert.boundingBox())!;
    expect(box.x + box.width, "an alert sits off screen").toBeLessThanOrEqual(390);
  }

  // Expanded, the row is one scrolling line, and the button that closes it stays on screen.
  await row.getByRole("button").click();
  const less = (await row.getByRole("button", { name: "Hide nominal status indicators" }).boundingBox())!;
  expect(less.x + less.width).toBeLessThanOrEqual(390);
});
