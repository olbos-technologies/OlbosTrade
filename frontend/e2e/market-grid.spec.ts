/**
 * The market grid (Markets > Grid): several symbols side by side, each with its own interval and price scale,
 * and a Maximize. In a real browser because the 2x2 layout, the phone stack, the maximised size and whether the
 * LOG scale really redraws the canvas are layout and pixels, which jsdom does not do.
 */
import { test, expect, type Page } from "@playwright/test";
import { stubBackend, expectNoHorizontalOverflow } from "./helpers";
import { diffShots, type Shot } from "./imageDiff";

const reply = (body: unknown) => ({ status: 200, contentType: "application/json", body: JSON.stringify(body) });

/** 15 minute regular-hours bars for 3 sessions; each symbol gets its own base so the charts differ. A steep climb, so log and linear scales differ visibly. */
function barsFor(symbol: string) {
  const base = 50 + ([...symbol].reduce((a, c) => a + c.charCodeAt(0), 0) % 60);
  const out: unknown[] = [];
  let i = 0;
  for (const date of ["2026-11-16", "2026-11-17", "2026-11-18"]) {
    for (let m = 9 * 60 + 30; m <= 15 * 60 + 45; m += 15) {
      const t = Date.parse(`${date}T00:00:00Z`) + (Math.floor(m / 60) + 5) * 3600e3 + (m % 60) * 60e3;
      const c = base * Math.pow(1.0045, i++) + Math.sin(i / 3);
      out.push({ timestamp: new Date(t).toISOString(), open: c - 0.2, high: c + 0.6, low: c - 0.6, close: c, volume: 100000 + i * 100 });
    }
  }
  return out;
}

const requested: string[] = [];

async function open(page: Page, width: number, height = 900) {
  requested.length = 0;
  await stubBackend(page);
  await page.route("**/api/**", (r) => r.fulfill(r.request().url().includes("/api/auth/status")
    ? reply({ auth_enabled: false, authenticated: false, user: null })
    : { status: 503, contentType: "application/json", body: "{}" }));
  await page.route("**/api/equity/chart/**", (r) => {
    const sym = new URL(r.request().url()).pathname.split("/").pop() ?? "X";
    requested.push(sym);
    return r.fulfill(reply({ bars: barsFor(sym), range: "5d", range_clamped: false, period: "5d" }));
  });
  await page.addInitScript(() => { try { if (!sessionStorage.getItem("c")) { localStorage.clear(); sessionStorage.setItem("c", "1"); } } catch { /* ignore */ } });
  await page.setViewportSize({ width, height });
  await page.goto("/terminal/markets/grid");
  await expect(page.getByRole("region", { name: /^Chart 4/ }).locator(".candlestick-chart")).toBeVisible();
}

const tile = (page: Page, i: number) => page.getByRole("region", { name: new RegExp(`^Chart ${i + 1}:`) });
const canvas = (page: Page, i: number) => tile(page, i).locator(".candlestick-chart__canvas");
async function shot(page: Page, i: number): Promise<Shot> {
  await page.mouse.move(2, 2);
  return canvas(page, i).screenshot({ animations: "disabled" });
}

test("desktop: four tiles in a 2x2 grid, each with its own symbol, and a last-bar line, never a LIVE badge", async ({ page }) => {
  await open(page, 1440);
  const boxes = [];
  for (let i = 0; i < 4; i++) boxes.push((await tile(page, i).boundingBox())!);
  expect(boxes[1].x).toBeGreaterThan(boxes[0].x + boxes[0].width - 2);       // 2 across
  expect(boxes[2].y).toBeGreaterThan(boxes[0].y + boxes[0].height - 2);      // 2 down
  expect(Math.abs(boxes[0].width - boxes[1].width)).toBeLessThanOrEqual(2);
  for (const [i, s] of ["SPY", "QQQ", "AAPL", "NVDA"].entries()) await expect(tile(page, i).getByLabel(`Symbol for chart ${i + 1}`)).toHaveValue(s);
  await expect(tile(page, 0).getByText(/Last bar Wed 15:45 ET/)).toBeVisible();
  for (let i = 0; i < 4; i++) expect((await tile(page, i).innerText()).toLowerCase()).not.toContain("live");
  expect(new Set(requested)).toEqual(new Set(["SPY", "QQQ", "AAPL", "NVDA"]));
  await expectNoHorizontalOverflow(page, 1440);
});

test("changing one tile's symbol redraws only that tile and fetches only that symbol", async ({ page }) => {
  await open(page, 1440);
  const before = [await shot(page, 0), await shot(page, 1), await shot(page, 2)];
  requested.length = 0;
  const box = tile(page, 3).getByLabel("Symbol for chart 4");
  await box.fill("tsla");
  await box.press("Enter");
  await expect(tile(page, 3)).toHaveAttribute("aria-label", /TSLA/);
  await expect(tile(page, 3).locator(".candlestick-chart")).toBeVisible();
  expect(requested).toEqual(["TSLA"]);
  for (let i = 0; i < 3; i++) expect((await diffShots(page, before[i], await shot(page, i))).total, `chart ${i + 1} must not change`).toBe(0);
});

test("LOG really redraws that tile's chart and LIN puts it back; the other tiles do not change", async ({ page }) => {
  await open(page, 1440);
  const lin = await shot(page, 1);
  const other = await shot(page, 0);
  await tile(page, 1).getByRole("button", { name: "LOG" }).click();
  await expect(tile(page, 1).getByRole("button", { name: "LOG" })).toHaveAttribute("aria-pressed", "true");
  await page.waitForTimeout(300);
  const log = await shot(page, 1);
  expect((await diffShots(page, lin, log)).total, "the log scale must change the picture").toBeGreaterThan(200);
  expect((await diffShots(page, other, await shot(page, 0))).total).toBe(0);
  await tile(page, 1).getByRole("button", { name: "LIN" }).click();
  await page.waitForTimeout(300);
  expect((await diffShots(page, lin, await shot(page, 1))).total, "back to linear: the original picture").toBe(0);
});

test("the scale choice is remembered after a reload", async ({ page }) => {
  await open(page, 1440);
  await tile(page, 2).getByRole("button", { name: "LOG" }).click();
  await page.reload();
  await expect(tile(page, 2).locator(".candlestick-chart")).toBeVisible();
  await expect(tile(page, 2).getByRole("button", { name: "LOG" })).toHaveAttribute("aria-pressed", "true");
});

test("Maximize fills the screen without refetching, Escape puts it back", async ({ page }) => {
  await open(page, 1440);
  const small = (await tile(page, 0).boundingBox())!;
  requested.length = 0;
  await tile(page, 0).getByRole("button", { name: "Maximize chart 1" }).click();
  await expect(tile(page, 0).getByRole("button", { name: "Restore chart 1" })).toBeVisible();
  const big = (await tile(page, 0).boundingBox())!;
  expect(big.width).toBeGreaterThan(1440 * 0.9);
  expect(big.height).toBeGreaterThan(900 * 0.7);
  expect(big.width).toBeGreaterThan(small.width * 1.7);
  await expect(canvas(page, 0)).toBeVisible();
  expect(requested, "maximising must not refetch").toEqual([]);
  await expectNoHorizontalOverflow(page, 1440);
  await page.keyboard.press("Escape");
  await expect(tile(page, 0).getByRole("button", { name: "Maximize chart 1" })).toBeVisible();
  const back = (await tile(page, 0).boundingBox())!;
  expect(Math.abs(back.width - small.width)).toBeLessThanOrEqual(2);
});

test("a tile whose data fails says so and the others still draw", async ({ page }) => {
  await open(page, 1440);
  await page.route("**/api/equity/chart/**", (r) => (new URL(r.request().url()).pathname.endsWith("/ZZZ")
    ? r.fulfill({ status: 503, contentType: "application/json", body: JSON.stringify({ error: "feed down" }) })
    : r.fallback()));
  const box = tile(page, 1).getByLabel("Symbol for chart 2");
  await box.fill("zzz");
  await box.press("Enter");
  await expect(tile(page, 1).getByRole("status").filter({ hasText: "Chart data unavailable for ZZZ" })).toBeVisible();
  await expect(canvas(page, 0)).toBeVisible();
  await expect(canvas(page, 2)).toBeVisible();
});

for (const w of [390, 320]) {
  test(`phone ${w}px: one tile per row, finger-sized controls, nothing overflows, Maximize fits the screen`, async ({ page }) => {
    await open(page, w, 844);
    const a = (await tile(page, 0).boundingBox())!, b = (await tile(page, 1).boundingBox())!;
    expect(Math.abs(a.x - b.x)).toBeLessThanOrEqual(2);                       // stacked, not side by side
    expect(b.y).toBeGreaterThanOrEqual(a.y + a.height - 2);
    expect(a.width).toBeLessThanOrEqual(w);
    for (const name of ["AUTO", "LIN", "LOG"]) {
      const btn = (await tile(page, 0).getByRole("button", { name, exact: true }).boundingBox())!;
      expect(btn.height, `${name} height`).toBeGreaterThanOrEqual(44);
      expect(btn.width, `${name} width`).toBeGreaterThanOrEqual(44);
    }
    const c = (await canvas(page, 0).boundingBox())!;
    expect(c.height, "the chart is tall enough to read").toBeGreaterThanOrEqual(220);
    await expectNoHorizontalOverflow(page, w);
    await tile(page, 0).getByRole("button", { name: "Maximize chart 1" }).click();
    const big = (await tile(page, 0).boundingBox())!;
    expect(big.width).toBeLessThanOrEqual(w + 1);
    expect(big.height).toBeGreaterThan(844 * 0.7);
    await expectNoHorizontalOverflow(page, w);
  });
}

test("it is in the Markets menu and a deep link opens it", async ({ page }) => {
  await open(page, 1440);
  await page.goto("/terminal/markets/watchlists");
  await page.getByRole("button", { name: "Grid", exact: true }).first().click();
  await expect(page).toHaveURL(/\/terminal\/markets\/grid$/);
  await expect(page.getByRole("region", { name: /^Chart 1:/ })).toBeVisible();
});
