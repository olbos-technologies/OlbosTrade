/**
 * What the broker's resting orders mean for a stock position: where its stop and target are, how far the price is from the stop, and what
 * it would lose if the stop filled at its price. Anything that cannot be worked out from a trusted read is null, never a guess.
 */
import { coverageIsReliable, type OrderBook, type RestingOrder } from "./orderCoverage";

type Position = {
  symbol?: string; underlying?: string; asset_type?: string; quantity?: number;
  avg_cost?: number | null; credit_received?: number | null; current_price?: number | null;
};

const finite = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n);
const upper = (s: unknown) => String(s ?? "").trim().toUpperCase();

export type Exit = {
  stop: number | null;
  target: number | null;
  /** Share of the latest price between it and the stop. Negative when the price is already past the stop. */
  stopDistance: number | null;
};

const NONE: Exit = { stop: null, target: null, stopDistance: null };

/** Orders that can still close this stock position: same stock (never an option on it), closing side, with shares left to fill. */
function closingOrders(p: Position, book: OrderBook | null | undefined): RestingOrder[] {
  if (p.asset_type !== "equity" || !finite(p.quantity) || p.quantity === 0 || !coverageIsReliable(book)) return [];
  const side = p.quantity > 0 ? "SELL" : "BUY";
  return (book!.orders ?? []).filter((o) => upper(o.sec_type) === "STK"
    && upper(o.symbol) === upper(p.symbol || p.underlying) && upper(o.action) === side && finite(o.remaining) && o.remaining > 0);
}

const stopsOf = (orders: RestingOrder[]) => orders.filter((o) => o.is_protective && finite(o.stop_price));

export function exitFor(p: Position, book: OrderBook | null | undefined): Exit {
  const orders = closingOrders(p, book);
  if (!orders.length) return NONE;
  const long = p.quantity! > 0;
  const nearest = (prices: number[], highest: boolean) => (prices.length ? (highest ? Math.max(...prices) : Math.min(...prices)) : null);
  const stop = nearest(stopsOf(orders).map((o) => o.stop_price!), long);
  const target = nearest(orders.filter((o) => !o.is_protective && finite(o.limit_price)).map((o) => o.limit_price!), !long);
  const now = p.current_price;
  const stopDistance = stop !== null && finite(now) && now > 0 ? (long ? now - stop : stop - now) / now : null;
  return { stop, target, stopDistance };
}

/** The result if every stop filled at its own price, or null unless every position is a stock whose stops cover it exactly. */
export function resultIfAllStopped(positions: Position[], book: OrderBook | null | undefined): number | null {
  if (!positions.length) return null;
  let total = 0;
  for (const p of positions) {
    const entry = finite(p.avg_cost) && p.avg_cost > 0 ? p.avg_cost : p.credit_received;
    const stops = stopsOf(closingOrders(p, book));
    const covered = stops.reduce((sum, o) => sum + o.remaining!, 0);
    if (!finite(entry) || entry <= 0 || !stops.length || covered !== Math.abs(p.quantity!)) return null;
    const side = p.quantity! > 0 ? 1 : -1;
    for (const o of stops) total += side * (o.stop_price! - entry) * o.remaining!;
  }
  return total;
}

/** "Long 37" or "Short 7" for a stock. Options and unreadable sizes keep the plain wording. */
export function sizeLabel(p: Position): string {
  if (!finite(p.quantity)) return "Qty unavailable";
  if (p.asset_type !== "equity" || p.quantity === 0) return `Qty ${p.quantity}`;
  return `${p.quantity > 0 ? "Long" : "Short"} ${Math.abs(p.quantity).toLocaleString("en-US")}`;
}
