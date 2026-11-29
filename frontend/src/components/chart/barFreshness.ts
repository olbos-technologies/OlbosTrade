/**
 * How old a chart's newest bar is, in words. The grid shows this on every tile instead of a "LIVE" badge:
 * our bars come from the same source as the Chart page, which can be delayed, so claiming "live" would
 * be a guess. What can be said truthfully is when the last bar started and how long ago that was.
 *
 *   ok       a recent bar, or the market is closed (an old last bar is then normal)
 *   old      during regular New York hours, no new bar for more than three bar lengths (at least 20 minutes)
 *   unknown  no usable bars
 *
 * Whether the market is "open" is judged from the clock only (weekdays 09:30-16:00 ET). Exchange holidays
 * are not known here, so on a holiday a tile may say "old" when the market is simply closed: the wording
 * states the age and never says the feed is broken.
 */
import type { IntervalKey } from "./timeframes";

export interface FreshBar { timestamp: string }
export type FreshnessState = "ok" | "old" | "unknown";
export interface Freshness { state: FreshnessState; text: string; ageMinutes: number | null }

const INTERVAL_MINUTES: Record<IntervalKey, number> = {
  "1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440, "1w": 10080, "1M": 43200,
};

const et = new Intl.DateTimeFormat("en-US", {
  timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});

function etParts(ms: number) {
  const p: Record<string, string> = {};
  for (const x of et.formatToParts(new Date(ms))) p[x.type] = x.value;
  return { weekday: p.weekday, minute: Number(p.hour) * 60 + Number(p.minute) };
}

/** Weekday between 09:30 and 16:00 New York time. */
export function isRegularHours(ms: number): boolean {
  const { weekday, minute } = etParts(ms);
  return weekday !== "Sat" && weekday !== "Sun" && minute >= 9 * 60 + 30 && minute < 16 * 60;
}

function ago(minutes: number): string {
  if (minutes < 1) return "under a minute ago";
  if (minutes < 60) return `${Math.floor(minutes)} min ago`;
  const h = minutes / 60;
  if (h < 48) return `${Math.floor(h)} h ago`;
  return `${Math.floor(h / 24)} days ago`;
}

export function barFreshness(bars: readonly FreshBar[], interval: IntervalKey, nowMs: number): Freshness {
  const last = bars.length ? Date.parse(bars[bars.length - 1].timestamp) : NaN;
  if (!Number.isFinite(last)) return { state: "unknown", text: "No bar time available", ageMinutes: null };
  const minutes = Math.max(0, (nowMs - last) / 60000);
  const when = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(new Date(last));
  const text = `Last bar ${when} ET · ${ago(minutes)}`;
  const intraday = INTERVAL_MINUTES[interval] <= 60;
  const threshold = Math.max(20, 3 * INTERVAL_MINUTES[interval]);
  const old = intraday && isRegularHours(nowMs) && minutes > threshold;
  return { state: old ? "old" : "ok", text, ageMinutes: minutes };
}
