import { describe, expect, it } from "vitest";
import { problemWith, resultOf, today } from "../JournalTradeForm";

const OPEN = { symbol: "MSFT", kind: "stock", contract: "", side: "long", quantity: "10", entry: "400.50", exit: "", fees: "", opened: "2026-12-01", closed: "", notes: "" };
const CLOSED = { ...OPEN, exit: "410.75", closed: "2026-12-10", fees: "2.50" };
const DAY = "2026-12-30";

describe("a trade typed into the journal", () => {
  it("accepts an open trade, a closed one, a worthless option and numbers written with commas", () => {
    for (const f of [OPEN, CLOSED, { ...CLOSED, kind: "option", exit: "0" }, { ...OPEN, quantity: "1,000", entry: "$1,400.5" }]) expect(problemWith(f, DAY)).toBeNull();
  });

  it.each([
    [{ symbol: "" }, /symbol/], [{ symbol: "MS FT" }, /symbol/], [{ quantity: "0" }, /above zero/], [{ quantity: "ten" }, /above zero/], [{ entry: "-4" }, /above zero/],
    [{ opened: "" }, /future/], [{ opened: "2026-12-31" }, /future/], [{ closed: "" }, /both/], [{ exit: "" }, /both/], [{ exit: "x" }, /number/],
    [{ closed: "2026-11-30" }, /before/], [{ closed: "2027-01-02" }, /future/], [{ fees: "lots" }, /fees/],
  ])("says what is wrong with %o", (change, words) => { expect(problemWith({ ...CLOSED, ...change }, DAY)).toMatch(words); });

  it("works out the result after fees, and none while it is open", () => {
    expect(resultOf(CLOSED)).toBeCloseTo(100);
    expect(resultOf({ ...CLOSED, side: "short" })).toBeCloseTo(-105);
    expect(resultOf({ ...CLOSED, kind: "option" })).toBeCloseTo(10247.5);
    expect(resultOf(OPEN)).toBeNull();
  });

  it("uses the person's own day, not the UTC one", () => { expect(today(new Date(2026, 11, 30, 23, 30))).toBe("2026-12-30"); });
});
