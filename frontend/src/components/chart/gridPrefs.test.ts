import { describe, expect, it } from "vitest";
import {
  GRID_LAYOUT_KEY, GRID_MAX_TILES, GRID_MIN_TILES, defaultGrid, newTile, normaliseGrid, readGrid, resizeGrid, setAllIntervals, setTile, writeGrid,
} from "./gridPrefs";

describe("defaults and validation", () => {
  it("starts with four liquid symbols on 15 minute bars, linear and auto-scaled", () => {
    const g = defaultGrid();
    expect(g.tiles.map((t) => t.symbol)).toEqual(["SPY", "QQQ", "AAPL", "NVDA"]);
    expect(g.tiles.every((t) => t.interval === "15m" && t.log === false && t.auto === true)).toBe(true);
  });

  it("clamps the default count to the allowed range", () => {
    expect(defaultGrid(0).tiles).toHaveLength(4);       // 0 is not a count: use the default
    expect(defaultGrid(1).tiles).toHaveLength(GRID_MIN_TILES);
    expect(defaultGrid(99).tiles).toHaveLength(GRID_MAX_TILES);
  });

  it("keeps good tiles, upper-cases symbols and drops tiles with a bad symbol (never guessing one)", () => {
    const g = normaliseGrid({ tiles: [
      { symbol: "msft", interval: "5m", log: true, auto: false },
      { symbol: "not a symbol!!", interval: "5m" },
      { symbol: 42 },
      null,
      { symbol: "tsla", interval: "1h" },
    ] });
    expect(g.tiles).toEqual([
      { symbol: "MSFT", interval: "5m", log: true, auto: false },
      { symbol: "TSLA", interval: "1h", log: false, auto: true },
    ]);
  });

  it("repairs an unknown interval and non-boolean flags", () => {
    const g = normaliseGrid({ tiles: [{ symbol: "A", interval: "7x", log: "yes", auto: 0 }, { symbol: "B" }] });
    expect(g.tiles[0]).toEqual({ symbol: "A", interval: "15m", log: false, auto: true });
  });

  it("falls back to the default when fewer than two valid tiles survive", () => {
    expect(normaliseGrid({ tiles: [{ symbol: "SPY" }] })).toEqual(defaultGrid());
    expect(normaliseGrid({ tiles: "nope" })).toEqual(defaultGrid());
    expect(normaliseGrid(null)).toEqual(defaultGrid());
    expect(normaliseGrid(7)).toEqual(defaultGrid());
  });

  it("never keeps more than four tiles", () => {
    const tiles = Array.from({ length: 9 }, (_, i) => ({ symbol: `S${i}`, interval: "15m" }));
    expect(normaliseGrid({ tiles }).tiles).toHaveLength(GRID_MAX_TILES);
  });
});

describe("editing", () => {
  it("resizing keeps the chosen tiles and adds default symbols not already on screen", () => {
    const g = { tiles: [newTile("SPY", "5m"), newTile("MSFT", "5m")] };
    const up = resizeGrid(g, 4);
    expect(up.tiles.map((t) => t.symbol)).toEqual(["SPY", "MSFT", "QQQ", "AAPL"]);
    expect(up.tiles[2].interval).toBe("5m");               // new tiles follow the first tile's interval
    expect(resizeGrid(up, 2).tiles.map((t) => t.symbol)).toEqual(["SPY", "MSFT"]);
  });

  it("setTile changes one tile and leaves the rest; an index out of range changes nothing", () => {
    const g = defaultGrid();
    const next = setTile(g, 1, { log: true });
    expect(next.tiles[1].log).toBe(true);
    expect(next.tiles[0]).toBe(g.tiles[0]);
    expect(setTile(g, 9, { log: true })).toBe(g);
    expect(setTile(g, -1, { log: true })).toBe(g);
  });

  it("setAllIntervals changes every interval and keeps symbols and scale choices", () => {
    const g = { tiles: [{ ...newTile("SPY"), log: true }, newTile("QQQ")] };
    const next = setAllIntervals(g, "1h");
    expect(next.tiles.map((t) => [t.symbol, t.interval, t.log])).toEqual([["SPY", "1h", true], ["QQQ", "1h", false]]);
  });
});

describe("storage", () => {
  const mem = () => { const m = new Map<string, string>(); return { m, getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => { m.set(k, v); } }; };

  it("round-trips a layout", () => {
    const s = mem();
    const g = { tiles: [{ ...newTile("MSFT", "5m"), log: true }, newTile("TSLA", "1h")] };
    writeGrid(s, g);
    expect(readGrid(s)).toEqual(g);
  });

  it("reads defaults from missing, blocked or hand-edited storage", () => {
    expect(readGrid(null)).toEqual(defaultGrid());
    expect(readGrid({ getItem: () => { throw new Error("blocked"); } })).toEqual(defaultGrid());
    const s = mem(); s.m.set(GRID_LAYOUT_KEY, "{not json");
    expect(readGrid(s)).toEqual(defaultGrid());
  });

  it("a write that throws is swallowed", () => {
    expect(() => writeGrid({ setItem: () => { throw new Error("quota"); } }, defaultGrid())).not.toThrow();
  });
});
