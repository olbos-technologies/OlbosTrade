import { expect, test, type Page } from "@playwright/test";
import { SIGNED_IN, expectNoHorizontalOverflow } from "./helpers";

/** Adding, changing and deleting a trade by hand, as a Free customer, against a small journal kept in the test. */
type Row = Record<string, unknown> & { id: string; manual: Record<string, string | null> };

async function open(page: Page, width: number, opts: { refuse?: boolean } = {}) {
  const rows: Row[] = [], sent: { method: string; path: string; body: Record<string, string | null> | null }[] = [];
  const entry = (id: string, body: Record<string, string | null>, notes: unknown): Row => {
    const { notes: _n, key: _k, ...manual } = body;
    const closed = manual.exit_price != null;
    return { id, trade_id: null, strategy: `${manual.side}_${manual.kind}`, underlying: manual.symbol, pre_trade_thesis: "", confidence_level: 3, market_context: "", post_trade_notes: notes,
      followed_rules: null, exit_felt_right: null, tags: [], loss_category: null, mistake_tags: [], mfe: null, mae: null, signal_score: null,
      pnl: closed ? (Number(manual.exit_price) - Number(manual.entry_price)) * Number(manual.quantity) - Number(manual.fees) : null,
      entry_date: manual.opened_on, exit_date: manual.closed_on, manual };
  };
  await page.route("**/api/**", (r) => {
    const req = r.request(), path = new URL(req.url()).pathname, method = req.method();
    if (path === "/api/auth/status") return r.fulfill({ json: { ...SIGNED_IN, user: { ...SIGNED_IN.user, tier: "free", operator: false, features: { account: "open", charts: "open", market_overview: "open", news: "open", journal: "open", performance: "pro" } } } });
    if (path.startsWith("/api/journal/trades")) {
      const body = req.postDataJSON(), id = path.split("/")[4];
      sent.push({ method, path, body });
      if (opts.refuse) return r.fulfill({ status: 503, json: {} });
      const at = rows.findIndex((e) => e.id === id);
      if (method === "POST") rows.push(entry(`t${rows.length}`, body, body.notes));
      if (method === "PUT") rows[at] = entry(id, body, rows[at].post_trade_notes);
      if (method === "DELETE") rows.splice(at, 1);
      return r.fulfill({ status: method === "POST" ? 201 : 200, json: {} });
    }
    if (path === "/api/journal/entries") return r.fulfill({ json: { entries: rows, total: rows.length } });
    return r.fulfill({ json: { impact: null } });
  });
  await page.setViewportSize({ width, height: 844 });
  await page.goto("/terminal/journal");
  return sent;
}

for (const width of [390, 1440]) test(`add, close and delete a trade by hand ${width}`, async ({ page }) => {
  const sent = await open(page, width);
  await expect(page.getByText("Add your trades to see how you are really doing.")).toBeVisible();
  await page.getByRole("button", { name: "Add trade" }).click();
  const form = page.getByRole("dialog", { name: "Add a trade" });
  await form.getByRole("button", { name: "Save trade" }).click();
  await expect(form.getByRole("alert")).toHaveText("Enter a symbol, such as MSFT.");
  expect(sent).toEqual([]);

  await form.getByLabel("Symbol").fill("msft");
  await form.getByLabel("Shares").fill("10");
  await form.getByLabel("Entry price").fill("400.50");
  await form.getByLabel("Opened on").fill("2026-01-05");
  await form.getByLabel("Notes (optional)").fill("Breakout");
  await expect(form.getByText("Open", { exact: true })).toBeVisible();
  await expectNoHorizontalOverflow(page, width);
  const save = (await form.getByRole("button", { name: "Save trade" }).boundingBox())!;
  expect(save.height).toBeGreaterThanOrEqual(44);
  await form.getByRole("button", { name: "Save trade" }).click();
  await expect(form).toHaveCount(0);
  expect(sent[0]).toEqual({ method: "POST", path: "/api/journal/trades", body: { symbol: "MSFT", kind: "stock", contract: null, side: "long", quantity: "10", entry_price: "400.50", exit_price: null,
    fees: "0", opened_on: "2026-01-05", closed_on: null, notes: "Breakout", key: expect.stringMatching(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/) } });

  const card = page.getByRole("button", { name: "Review journal entry MSFT" });
  await expect(card).toContainText("Breakout");
  await card.click();
  await page.getByRole("button", { name: "Change trade" }).click();
  const change = page.getByRole("dialog", { name: "Change trade" });
  await expect(change.getByLabel("Entry price")).toHaveValue("400.50");
  await change.getByLabel("Exit price (empty if open)").fill("390.50");
  await change.getByLabel("Closed on (empty if open)").fill("2026-01-09");
  await expect(change.getByText("-$100.00")).toBeVisible();
  await change.getByRole("button", { name: "Save trade" }).click();
  await expect(card).toContainText("-$100");
  await expect(card).toContainText("CLOSED");

  await card.click();
  await page.getByRole("button", { name: "Delete trade" }).click();
  expect(sent.filter((s) => s.method === "DELETE")).toEqual([]);
  await page.getByRole("button", { name: "Delete for good" }).click();
  await expect(card).toHaveCount(0);
  expect(sent.map((s) => s.method)).toEqual(["POST", "PUT", "DELETE"]);
});

test("a save that cannot be confirmed keeps the form, and saving again is the same trade", async ({ page }) => {
  const sent = await open(page, 1440, { refuse: true });
  await page.getByRole("button", { name: "Add trade" }).click();
  const form = page.getByRole("dialog", { name: "Add a trade" });
  await form.getByLabel("Symbol").fill("SPY");
  await form.getByLabel("Shares").fill("2");
  await form.getByLabel("Entry price").fill("600");
  await form.getByRole("button", { name: "Save trade" }).click();
  await expect(form.getByRole("alert")).toContainText("it will not be added twice");
  await expect(form.getByLabel("Symbol")).toHaveValue("SPY");
  await form.getByRole("button", { name: "Save trade" }).click();
  await expect.poll(() => sent.length).toBe(2);
  expect(sent[1].body!.key).toBe(sent[0].body!.key);
});
