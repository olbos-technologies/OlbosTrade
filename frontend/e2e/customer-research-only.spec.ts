// @ts-expect-error -- the project has no Node types; Playwright runs this file in Node.
import { readFileSync } from "node:fs";
import { expect, test, type Page } from "@playwright/test";
import { SIGNED_IN, expectNoHorizontalOverflow } from "./helpers";
import { bars } from "./workspaceMocks";
import { PAGE_FEATURE, pageState } from "../src/utils/customerMode";

/**
 * A customer gets what their plan includes, minus everything that is not approved for customers yet, and none of the operator's desk. The
 * server enforces it (backend/tests/test_access.py, test_features.py). These check that the app a customer sees needs nothing the server
 * refuses, using the server's own catalogue.
 */
type Feature = { key: string; plan: string; routes: { method: string; path: RegExp }[]; offered: boolean };
const source = readFileSync("../backend/app/services/features.py", "utf8").split("FEATURES: tuple")[1].split("\n)\n")[0];
const FEATURES: Feature[] = source.split("_feature(").slice(1).map((text: string) => {
  const routes = [...text.matchAll(/"([A-Z]+) (\/api[^"]*)"/g)].map((m) => ({ method: m[1], path: new RegExp(`^${m[2].replace(/\{[^}]+\}/g, "[^/]+")}$`) }));
  return { key: text.match(/"([a-z_]+)"/)![1], plan: text.match(/TIER_([A-Z]+)/)![1].toLowerCase(), routes, offered: routes.length > 0 && !text.includes("needs_approval=True") };
});
const RANK: Record<string, number> = { free: 0, pro: 1, elite: 2 };
const states = (tier: string) => Object.fromEntries(FEATURES.map((f) => [f.key, !f.offered ? "later" : RANK[tier] >= RANK[f.plan] ? "open" : f.plan]));

async function open(page: Page, route: string, operator: boolean | null, width = 1440, tier = "elite") {
  const refused = new Set<string>();
  await page.route("**/api/**", (r) => {
    const method = r.request().method(), path = new URL(r.request().url()).pathname;
    if (path === "/api/auth/status") return r.fulfill({ json: { ...SIGNED_IN, user: { ...SIGNED_IN.user, tier, operator, features: states(tier) } } });
    if (!FEATURES.some((f) => states(tier)[f.key] === "open" && f.routes.some((o) => o.method === method && o.path.test(path)))) { refused.add(`${method} ${path}`); return r.fulfill({ status: 403, json: { detail: "no" } }); }
    return r.fulfill({ json: path.startsWith("/api/equity/chart/") ? { bars: bars("MSFT") } : path.startsWith("/api/market/snapshot/") ? { last_close: 524.51, change_pct: 1.24 }
      : path === "/api/analytics/by-mode" ? { total_trades: 0, modes: {} } : {} });
  });
  await page.setViewportSize({ width, height: 1000 });
  await page.goto("/terminal/" + route);
  await expect(page.locator("main").first()).toBeVisible();
  await page.waitForTimeout(700);
  return refused;
}

const url = (key: string) => key.replace(/:/g, "/");

test("the server's catalogue was read", () => {
  expect(FEATURES.length).toBeGreaterThan(12);
  expect(states("free")).toMatchObject({ charts: "open", performance: "pro", unusual_options: "pro", daily_signals: "later", broker: "later", copilot: "later" });
});

for (const [tier, width] of [["free", 390], ["free", 1440], ["elite", 390], ["elite", 1440]] as const) for (const key of Object.keys(PAGE_FEATURE)) {
  if (pageState(key, states(tier)) !== "open") continue;
  test(`${tier} page ${key} asks for nothing the server refuses ${width}`, async ({ page }) => {
    const refused = await open(page, url(key), false, width, tier);
    expect([...refused]).toEqual([]);
    await expect(page.getByText(/failed to render|Page unavailable|Not available for your account|Included in the/)).toHaveCount(0);
    await expectNoHorizontalOverflow(page, width);
  });
}

test("a customer sees no desk controls and no closed page in any menu", async ({ page }) => {
  await open(page, "", false);
  await expect(page).toHaveURL(/\/terminal\/markets\/chart$/);
  await expect(page.getByRole("button", { name: /kill switch|autopilot|copilot|^manual$/i })).toHaveCount(0);
  await expect(page.getByText(/ENV|PAPER|AUTOPILOT/)).toHaveCount(0);
  const nav = page.getByRole("navigation", { name: "Workspace navigation" });
  for (const name of ["Command Center", "Trade Desk", "Signals", "Risk", "Brokers"]) await expect(nav.getByRole("button", { name, exact: true })).toHaveCount(0);
  for (const name of ["Markets", "Journal", "Performance", "Account"]) await expect(nav.getByRole("button", { name, exact: true })).toBeVisible();
  const picks = await page.getByRole("combobox", { name: /Panel shown in the/ }).first().locator("option").allTextContents();
  expect(picks).toEqual(["Watchlist", "Unusual options", "News & catalysts"]);
  const search = page.getByRole("textbox", { name: "Find a workspace" });
  await search.fill("Signals");
  await expect(page.getByRole("button", { name: "Signals →", exact: true })).toHaveCount(0);
});

test("a customer who saved the operator's panels still gets only their own", async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem("olbos.workspace.layout.v1", JSON.stringify({ v: 1, chartFrac: 0.7, topFrac: 0.6, sideSplit: 0.5, sideOpen: true, bottomOpen: true, sideTop: "positions", sideBottom: "setups", bottom: "scanner" })));
  expect([...(await open(page, "markets/chart", false))]).toEqual([]);
});

for (const operator of [false, true]) {
  test(`signing in through the form shows the right app at once, without a reload (operator ${operator})`, async ({ page }) => {
    await page.route("**/api/**", (r) => {
      const path = new URL(r.request().url()).pathname;
      if (path === "/api/auth/status") return r.fulfill({ json: { auth_enabled: true, authenticated: false, user: null } });
      if (path === "/api/auth/login") return r.fulfill({ json: { user: { ...SIGNED_IN.user, operator, features: states("pro") } } });
      return r.fulfill({ status: 503, json: {} });
    });
    await page.goto("/terminal/dashboard");
    await page.locator('input[type="email"]').fill("someone@example.test");
    await page.locator('input[type="password"]').fill("a long password");
    await page.locator('input[type="password"]').press("Enter");
    await expect(page.locator(".app-shell")).toBeVisible();
    await expect(page).toHaveURL(operator ? /\/terminal\/dashboard$/ : /\/terminal\/markets\/chart$/);
    await expect(page.getByRole("button", { name: /kill switch/i })).toHaveCount(operator ? 1 : 0);
  });
}

test("a phone shows a customer only their tabs", async ({ page }) => {
  await open(page, "journal", false, 390);
  const tabs = page.getByRole("navigation", { name: "Primary" }).getByRole("button");
  expect(await tabs.allTextContents()).toEqual(["Markets", "Journal", "Performance", "More"]);
  await expect(page.getByTestId("mobile-exec-trigger")).toHaveCount(0);
});

test("Free is told which plan has a page, and does not see it in a menu", async ({ page }) => {
  const refused = await open(page, "analytics", false, 390, "free");
  await expect(page.getByRole("heading", { name: "Included in the Pro plan" })).toBeVisible();
  expect([...refused]).toEqual([]);
  expect(await page.getByRole("navigation", { name: "Primary" }).getByRole("button").allTextContents()).toEqual(["Markets", "Journal", "More"]);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.getByRole("button", { name: "Open charts" }).click();
  await expect(page.getByRole("combobox", { name: /Panel shown in the/ }).first()).toBeVisible();
  expect(await page.getByRole("combobox", { name: /Panel shown in the/ }).first().locator("option").allTextContents()).toEqual(["Watchlist", "News & catalysts"]);
  await expect(page.getByRole("navigation", { name: "Workspace navigation" }).getByRole("button", { name: "Performance" })).toHaveCount(0);
});

for (const route of ["equity", "options/signals", "options/flow", "strat/calendar", "strat/readiness", "trade/overview", "trade/copilot", "risk/heat", "account/brokers",
  "system/broker", "lab/scenario", "scan", "backtest", "settings"]) {
  test(`a customer who types /${route} is told it is not theirs`, async ({ page }) => {
    const refused = await open(page, route, false);
    await expect(page.getByRole("heading", { name: "Not available for your account" })).toBeVisible();
    expect([...refused]).toEqual([]);
    await page.getByRole("button", { name: "Open charts" }).click();
    await expect(page).toHaveURL(/\/terminal\/markets\/chart$/);
  });
}

for (const operator of [true, null]) {
  test(`the operator keeps everything (server says ${operator})`, async ({ page }) => {
    await open(page, "dashboard", operator);
    await expect(page).toHaveURL(/\/terminal\/dashboard$/);
    await expect(page.getByRole("button", { name: /kill switch/i }).first()).toBeVisible();
    await expect(page.getByRole("button", { name: "AUTOPILOT" })).toBeVisible();
    const nav = page.getByRole("navigation", { name: "Workspace navigation" });
    for (const name of ["Command Center", "Trade Desk", "Signals", "Risk", "Brokers"]) await expect(nav.getByRole("button", { name, exact: true })).toBeVisible();
    await page.goto("/terminal/strat/calendar");
    await expect(page.getByRole("heading", { name: "Not available for your account" })).toHaveCount(0);
  });
}
