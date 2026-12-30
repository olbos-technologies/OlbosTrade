import { describe, expect, it } from "vitest";
import { exitFor, resultIfAllStopped, sizeLabel } from "../positionRisk";
import type { OrderBook } from "../orderCoverage";

const long = { symbol: "MU", asset_type: "equity", quantity: 12, avg_cost: 800, current_price: 700 };
const short = { symbol: "ASML", asset_type: "equity", quantity: -7, avg_cost: 1300, current_price: 1250 };
const book: OrderBook = {
  available: true, source: "refreshed", unprotected_is_reliable: true, positions_without_stop: [],
  orders: [
    { order_id: 1, symbol: "MU", sec_type: "STK", action: "SELL", quantity: 12, remaining: 12, stop_price: 665, is_protective: true },
    { order_id: 2, symbol: "MU", sec_type: "STK", action: "SELL", quantity: 12, remaining: 12, limit_price: 1000 },
    { order_id: 3, symbol: "ASML", sec_type: "STK", action: "BUY", quantity: 7, remaining: 7, stop_price: 1400, is_protective: true },
    { order_id: 4, symbol: "ASML", sec_type: "STK", action: "BUY", quantity: 7, remaining: 7, limit_price: 1000 },
    { order_id: 5, symbol: "MU", sec_type: "STK", action: "BUY", quantity: 5, remaining: 5, limit_price: 600 },
  ],
};
const orders = (change: (o: NonNullable<OrderBook["orders"]>) => NonNullable<OrderBook["orders"]>): OrderBook => ({ ...book, orders: change(book.orders!) });

describe("exits read from the broker's orders", () => {
  it("finds the stop, target and distance on both sides, and ignores an order that adds to the position", () => {
    expect(exitFor(long, book)).toEqual({ stop: 665, target: 1000, stopDistance: 0.05 });
    expect(exitFor(short, book)).toEqual({ stop: 1400, target: 1000, stopDistance: 0.12 });
  });
  it("shows a price already past its stop as negative", () => {
    expect(exitFor({ ...long, current_price: 650 }, book).stopDistance).toBeLessThan(0);
  });
  it("knows nothing from a stale or failed read, an option, or a missing price", () => {
    for (const bad of [null, { ...book, source: "cached" }, { ...book, unprotected_is_reliable: false }]) {
      expect(exitFor(long, bad)).toEqual({ stop: null, target: null, stopDistance: null });
      expect(resultIfAllStopped([long], bad)).toBeNull();
    }
    expect(exitFor({ ...long, asset_type: "options" }, book).stop).toBeNull();
    expect(exitFor({ ...long, current_price: null }, book)).toEqual({ stop: 665, target: 1000, stopDistance: null });
  });
});

describe("only orders that can still close the shares count", () => {
  const option = { order_id: 9, symbol: "MU", sec_type: "OPT", action: "SELL", quantity: 12, remaining: 12, stop_price: 2, is_protective: true };
  it("ignores an option order on the same ticker", () => {
    expect(exitFor(long, orders((o) => [...o, { ...option, stop_price: 690 }])).stop).toBe(665);
    expect(exitFor(long, orders(() => [option])).stop).toBeNull();
    expect(resultIfAllStopped([long], orders(() => [option]))).toBeNull();
    expect(exitFor(long, orders(() => [{ ...option, sec_type: undefined }])).stop).toBeNull();
  });
  it("uses the shares still to fill, not the original size", () => {
    const partly = orders((o) => o.map((x) => ({ ...x, quantity: 12, remaining: 8 })));
    expect(resultIfAllStopped([{ ...long, quantity: 8 }], partly)).toBe(8 * (665 - 800));
    expect(resultIfAllStopped([long], partly)).toBeNull();
    expect(exitFor(long, orders((o) => o.map((x) => ({ ...x, remaining: 0 })))).stop).toBeNull();
  });
});

describe("the result if every stop filled at its price", () => {
  it("adds up both sides", () => expect(resultIfAllStopped([long, short], book)).toBe(12 * (665 - 800) - 7 * (1400 - 1300)));
  it("gives no total when any position is not fully covered", () => {
    expect(resultIfAllStopped([], book)).toBeNull();
    expect(resultIfAllStopped([long, { ...short, symbol: "NONE" }], book)).toBeNull();
    expect(resultIfAllStopped([long, { ...short, asset_type: "options" }], book)).toBeNull();
    expect(resultIfAllStopped([long], orders((o) => o.map((x) => ({ ...x, remaining: 6 }))))).toBeNull();
    expect(resultIfAllStopped([{ ...long, avg_cost: 0 }], book)).toBeNull();
  });
});

it("says long or short in words", () => {
  expect([sizeLabel(long), sizeLabel(short), sizeLabel({ ...long, quantity: undefined }), sizeLabel({ ...short, asset_type: "options" })])
    .toEqual(["Long 12", "Short 7", "Qty unavailable", "Qty -7"]);
});
