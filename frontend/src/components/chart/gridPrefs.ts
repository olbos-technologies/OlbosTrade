/**
 * The market grid's layout: two to four tiles, each with its own symbol, bar interval and price-scale
 * mode. Saved in this browser; storage can be missing, blocked or edited by hand, so every read is
 * validated and falls back to a default. A symbol must pass the same check as everywhere else in the app.
 */
import { INTERVAL_OPTIONS, type IntervalKey } from "./timeframes";
import { normalizeSymbol } from "../../workspace/layout";

export const GRID_LAYOUT_KEY = "olbos.grid.layout";
export const GRID_INDICATORS_KEY = "olbos.grid.indicators";
export const GRID_MIN_TILES = 2;
export const GRID_MAX_TILES = 4;

export interface GridTile {
  symbol: string;
  interval: IntervalKey;
  /** Logarithmic price scale (false: linear). */
  log: boolean;
  /** Auto-scale the price axis to the bars in view (false: the scale is left where it is). */
  auto: boolean;
}
export interface GridLayout { tiles: GridTile[] }

/** Liquid names to start from. Not a recommendation: just four symbols that always have data. */
export const DEFAULT_GRID_SYMBOLS = ["SPY", "QQQ", "AAPL", "NVDA"] as const;
const DEFAULT_INTERVAL: IntervalKey = "15m";

const KNOWN = new Set<string>(INTERVAL_OPTIONS.map((o) => o.key));
const isInterval = (v: unknown): v is IntervalKey => typeof v === "string" && KNOWN.has(v);

export function newTile(symbol: string, interval: IntervalKey = DEFAULT_INTERVAL): GridTile {
  return { symbol, interval, log: false, auto: true };
}

export function defaultGrid(count = 4): GridLayout {
  const n = Math.min(GRID_MAX_TILES, Math.max(GRID_MIN_TILES, Math.trunc(count) || 4));
  return { tiles: DEFAULT_GRID_SYMBOLS.slice(0, n).map((s) => newTile(s)) };
}

function cleanTile(t: unknown): GridTile | null {
  if (!t || typeof t !== "object") return null;
  const o = t as Record<string, unknown>;
  const symbol = typeof o.symbol === "string" ? normalizeSymbol(o.symbol) : null;
  if (!symbol) return null;                                   // a tile with no valid symbol is dropped, never guessed at
  return {
    symbol,
    interval: isInterval(o.interval) ? o.interval : DEFAULT_INTERVAL,
    log: o.log === true,
    auto: o.auto !== false,
  };
}

/** Any input turned into a valid layout: valid tiles only, between GRID_MIN_TILES and GRID_MAX_TILES of them. */
export function normaliseGrid(input: unknown): GridLayout {
  const raw = input && typeof input === "object" ? (input as { tiles?: unknown }).tiles : undefined;
  if (!Array.isArray(raw)) return defaultGrid();
  const tiles = raw.map(cleanTile).filter((t): t is GridTile => t !== null).slice(0, GRID_MAX_TILES);
  return tiles.length >= GRID_MIN_TILES ? { tiles } : defaultGrid();
}

/** Change the number of tiles. Tiles already chosen stay; each new one takes the first default symbol not on screen. */
export function resizeGrid(layout: GridLayout, count: number): GridLayout {
  const n = Math.min(GRID_MAX_TILES, Math.max(GRID_MIN_TILES, Math.trunc(count) || layout.tiles.length));
  const tiles = layout.tiles.slice(0, n);
  const interval = tiles[0]?.interval ?? DEFAULT_INTERVAL;
  while (tiles.length < n) {
    const fresh = DEFAULT_GRID_SYMBOLS.find((s) => !tiles.some((t) => t.symbol === s)) ?? DEFAULT_GRID_SYMBOLS[tiles.length];
    tiles.push(newTile(fresh, interval));
  }
  return { tiles };
}

export function setTile(layout: GridLayout, index: number, patch: Partial<GridTile>): GridLayout {
  if (index < 0 || index >= layout.tiles.length) return layout;
  return { tiles: layout.tiles.map((t, i) => (i === index ? { ...t, ...patch } : t)) };
}

/** Set every tile to one bar interval, keeping each tile's own symbol and scale choices. */
export function setAllIntervals(layout: GridLayout, interval: IntervalKey): GridLayout {
  return { tiles: layout.tiles.map((t) => ({ ...t, interval })) };
}

export function readGrid(storage?: Pick<Storage, "getItem"> | null): GridLayout {
  try {
    const raw = storage?.getItem(GRID_LAYOUT_KEY);
    return raw == null ? defaultGrid() : normaliseGrid(JSON.parse(raw));
  } catch {
    return defaultGrid();
  }
}

export function writeGrid(storage: Pick<Storage, "setItem"> | null | undefined, layout: GridLayout): void {
  try { storage?.setItem(GRID_LAYOUT_KEY, JSON.stringify(normaliseGrid(layout))); } catch { /* lasts this visit */ }
}
