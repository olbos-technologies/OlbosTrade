/**
 * The market grid: which requests go out, that each chart stands on its own, what the scale toggles pass to the
 * chart, maximise and restore, and that a tile says how old its newest bar is instead of claiming to be live.
 * The chart is mocked to record what it is asked to draw; the data source is controlled.
 */
import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";

import MarketGrid from "../MarketGrid";
import { api } from "../../api/client";
import { GRID_LAYOUT_KEY } from "../../components/chart/gridPrefs";

type Drawn = { bars: number; logScale?: boolean; autoScale?: boolean };
let drawn: Drawn[] = [];
vi.mock("../../components/CandlestickChart", () => ({
  default: (p: { bars: unknown[]; logScale?: boolean; autoScale?: boolean }) => {
    drawn.push({ bars: p.bars.length, logScale: p.logScale, autoScale: p.autoScale });
    return <div data-testid="chart" data-bars={p.bars.length} data-log={String(p.logScale)} data-auto={String(p.autoScale)} />;
  },
}));
vi.mock("../../api/client", () => ({ getOperatorApiKey: () => "", setOperatorApiKey: vi.fn(), api: { getEquityChart: vi.fn() } }));

const getChart = vi.mocked(api.getEquityChart);
type Params = { timeframe?: string; range?: string; limit?: number };
const calls = () => getChart.mock.calls.map((c) => ({ symbol: c[0] as string, ...(c[1] as Params) }));

const series = (closes: number[], lastIso = "2026-11-20T21:00:00Z") => ({
  bars: closes.map((c, i) => ({
    timestamp: new Date(Date.parse(lastIso) - (closes.length - 1 - i) * 15 * 60000).toISOString(),
    open: c, high: c + 1, low: c - 1, close: c, volume: 1000,
  })),
});
const UP = series([100, 101, 102, 103]);                      // +0.98% on the last bar

function answerWith(by: (symbol: string, interval: string) => unknown) {
  getChart.mockImplementation(((symbol: string, p: Params) => {
    const r = by(symbol, p.timeframe as string);
    return r instanceof Error ? Promise.reject(r) : Promise.resolve(r);
  }) as never);
}

beforeEach(() => { drawn = []; getChart.mockReset(); localStorage.clear(); answerWith(() => UP); });
afterEach(() => { cleanup(); localStorage.clear(); vi.useRealTimers(); });

const tiles = () => screen.getAllByRole("region", { name: /^Chart \d/ });
const settle = async () => { await waitFor(() => expect(screen.queryAllByLabelText(/^Loading chart/)).toHaveLength(0)); };
const tile = (i: number) => within(tiles()[i]);

describe("what it asks for", () => {
  it("by default shows four charts, SPY QQQ AAPL NVDA on 15 minute bars with the 5 day range", async () => {
    render(<MarketGrid />);
    await settle();
    expect(tiles().map((t) => t.getAttribute("aria-label"))).toEqual([
      "Chart 1: SPY, 15 minutes", "Chart 2: QQQ, 15 minutes", "Chart 3: AAPL, 15 minutes", "Chart 4: NVDA, 15 minutes",
    ]);
    expect(calls().map((c) => [c.symbol, c.timeframe, c.range])).toEqual([
      ["SPY", "15m", "5d"], ["QQQ", "15m", "5d"], ["AAPL", "15m", "5d"], ["NVDA", "15m", "5d"],
    ]);
  });

  it("changing one chart's symbol fetches only that chart", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    const box = tile(1).getByLabelText("Symbol for chart 2");
    fireEvent.change(box, { target: { value: "msft" } });
    fireEvent.submit(box.closest("form")!);
    await settle();
    expect(calls().map((c) => c.symbol)).toEqual(["MSFT"]);
    expect(tile(1).getByLabelText("Symbol for chart 2")).toHaveValue("MSFT");
  });

  it("an invalid symbol is refused with a message and sends no request", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    const box = tile(0).getByLabelText("Symbol for chart 1");
    fireEvent.change(box, { target: { value: "not a symbol!!" } });
    fireEvent.submit(box.closest("form")!);
    expect(tile(0).getByRole("alert")).toHaveTextContent("Not a valid symbol");
    expect(box).toHaveAttribute("aria-invalid", "true");
    expect(getChart).not.toHaveBeenCalled();
    fireEvent.blur(box);                                                  // leaving the box puts the real symbol back
    expect(box).toHaveValue("SPY");
    expect(tile(0).queryByRole("alert")).toBeNull();
  });

  it("changing one chart's interval fetches only that chart, with the range that suits it", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    fireEvent.change(tile(2).getByLabelText("Bar interval for chart 3"), { target: { value: "1h" } });
    await settle();
    expect(calls().map((c) => [c.symbol, c.timeframe, c.range])).toEqual([["AAPL", "1h", "1m"]]);
  });

  it("'All intervals' sets every chart to one interval and keeps each symbol", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    fireEvent.change(screen.getByLabelText("Set every chart to one interval"), { target: { value: "5m" } });
    await settle();
    expect(calls().map((c) => [c.symbol, c.timeframe]).sort()).toEqual([["AAPL", "5m"], ["NVDA", "5m"], ["QQQ", "5m"], ["SPY", "5m"]]);
  });

  it("the number of charts can be changed, and the ones already chosen stay", async () => {
    render(<MarketGrid />);
    await settle();
    fireEvent.change(screen.getByLabelText("Number of charts"), { target: { value: "2" } });
    expect(tiles().map((t) => t.getAttribute("aria-label"))).toEqual(["Chart 1: SPY, 15 minutes", "Chart 2: QQQ, 15 minutes"]);
    fireEvent.change(screen.getByLabelText("Number of charts"), { target: { value: "3" } });
    await settle();
    expect(tiles()).toHaveLength(3);
    expect(tiles()[2].getAttribute("aria-label")).toBe("Chart 3: AAPL, 15 minutes");
  });
});

describe("each chart stands on its own", () => {
  it("one chart whose request fails says so for itself and the others still draw", async () => {
    answerWith((symbol) => (symbol === "QQQ" ? new Error("feed down") : UP));
    render(<MarketGrid />);
    await settle();
    expect(tile(1).getByRole("status")).toHaveTextContent("Chart data unavailable for QQQ. feed down");
    expect(within(tiles()[1]).queryByTestId("chart")).toBeNull();
    for (const i of [0, 2, 3]) expect(tile(i).getByTestId("chart")).toBeTruthy();
  });

  it("a chart that returns no bars says so and shows no age or price", async () => {
    answerWith((symbol) => (symbol === "AAPL" ? { bars: [] } : UP));
    render(<MarketGrid />);
    await settle();
    expect(tile(2).getByRole("status")).toHaveTextContent("No bars returned for AAPL at this interval.");
    expect(tile(2).queryByText(/Last bar/)).toBeNull();
    expect(tile(2).queryByLabelText(/^Last close/)).toBeNull();
  });
});

describe("price scale toggles", () => {
  it("every chart starts auto-scaled and linear, and the chart is told so", async () => {
    render(<MarketGrid />);
    await settle();
    for (const i of [0, 1, 2, 3]) {
      const c = tile(i).getByTestId("chart");
      expect(c).toHaveAttribute("data-log", "false");
      expect(c).toHaveAttribute("data-auto", "true");
    }
    expect(tile(0).getByRole("button", { name: "AUTO" })).toHaveAttribute("aria-pressed", "true");
    expect(tile(0).getByRole("button", { name: "LIN" })).toHaveAttribute("aria-pressed", "true");
    expect(tile(0).getByRole("button", { name: "LOG" })).toHaveAttribute("aria-pressed", "false");
  });

  it("LOG changes only that chart, LIN turns it back, AUTO toggles", async () => {
    render(<MarketGrid />);
    await settle();
    fireEvent.click(tile(1).getByRole("button", { name: "LOG" }));
    expect(tile(1).getByTestId("chart")).toHaveAttribute("data-log", "true");
    expect(tile(1).getByRole("button", { name: "LOG" })).toHaveAttribute("aria-pressed", "true");
    expect(tile(1).getByRole("button", { name: "LIN" })).toHaveAttribute("aria-pressed", "false");
    expect(tile(0).getByTestId("chart")).toHaveAttribute("data-log", "false");
    fireEvent.click(tile(1).getByRole("button", { name: "LIN" }));
    expect(tile(1).getByTestId("chart")).toHaveAttribute("data-log", "false");
    fireEvent.click(tile(1).getByRole("button", { name: "AUTO" }));
    expect(tile(1).getByTestId("chart")).toHaveAttribute("data-auto", "false");
    fireEvent.click(tile(1).getByRole("button", { name: "AUTO" }));
    expect(tile(1).getByTestId("chart")).toHaveAttribute("data-auto", "true");
  });

  it("changing a scale sends no new request", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    fireEvent.click(tile(0).getByRole("button", { name: "LOG" }));
    expect(getChart).not.toHaveBeenCalled();
  });

  it("the layout, including scale choices, is saved and restored", async () => {
    const { unmount } = render(<MarketGrid />);
    await settle();
    fireEvent.click(tile(3).getByRole("button", { name: "LOG" }));
    const saved = JSON.parse(localStorage.getItem(GRID_LAYOUT_KEY)!);
    expect(saved.tiles[3]).toMatchObject({ symbol: "NVDA", log: true });
    unmount();
    render(<MarketGrid />);
    await settle();
    expect(tile(3).getByTestId("chart")).toHaveAttribute("data-log", "true");
  });

  it("a hand-edited, broken layout falls back to the default instead of crashing", async () => {
    localStorage.setItem(GRID_LAYOUT_KEY, JSON.stringify({ tiles: [{ symbol: "<script>" }] }));
    render(<MarketGrid />);
    await settle();
    expect(tiles()).toHaveLength(4);
  });
});

describe("maximise", () => {
  it("fills the screen, keeps the other charts mounted, and Escape or Restore puts it back", async () => {
    render(<MarketGrid />);
    await settle();
    getChart.mockClear();
    fireEvent.click(tile(2).getByRole("button", { name: "Maximize chart 3" }));
    expect(tiles()[2]).toHaveClass("mg-tile--max");
    expect(tile(2).getByRole("button", { name: "Restore chart 3" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId("chart")).toHaveLength(4);               // nothing was unmounted or refetched
    expect(getChart).not.toHaveBeenCalled();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(tiles()[2]).not.toHaveClass("mg-tile--max");
    fireEvent.click(tile(2).getByRole("button", { name: "Maximize chart 3" }));
    fireEvent.click(tile(2).getByRole("button", { name: "Restore chart 3" }));
    expect(tiles()[2]).not.toHaveClass("mg-tile--max");
  });

  it("changing the number of charts while one is maximised puts it back", async () => {
    render(<MarketGrid />);
    await settle();
    fireEvent.click(tile(3).getByRole("button", { name: "Maximize chart 4" }));
    fireEvent.change(screen.getByLabelText("Number of charts"), { target: { value: "2" } });
    expect(document.querySelector(".mg-tile--max")).toBeNull();
  });
});

describe("what each tile says about its data", () => {
  it("shows the last close and the change from the previous bar, with an arrow and a sign", async () => {
    render(<MarketGrid />);
    await settle();
    const q = tile(0).getByLabelText(/^Last close 103/);
    expect(q).toHaveTextContent("103.00");
    expect(q).toHaveTextContent("▲ +0.98%");
    expect(q.getAttribute("aria-label")).toContain("up 0.98 percent from the previous bar");
  });

  it("a falling last bar says so with a down arrow and a minus", async () => {
    answerWith(() => series([103, 102, 101, 100]));
    render(<MarketGrid />);
    await settle();
    expect(tile(0).getByLabelText(/^Last close 100/)).toHaveTextContent("▼ −0.99%");
  });

  it("states when the newest bar started and how long ago, and never says live", async () => {
    render(<MarketGrid />);
    await settle();
    const foot = tile(0).getByText(/Last bar/);
    expect(foot.textContent).toMatch(/^Last bar Fri 16:00 ET · /);
    for (const t of tiles()) expect(t.textContent!.toLowerCase()).not.toContain("live");      // no tile claims to be live
  });

  it("during New York market hours, a chart with no new bar for a long time is marked as such", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-18T16:00:00Z"));                  // Wednesday 11:00 ET
    answerWith(() => series([100, 101], "2026-11-18T15:00:00Z"));        // newest bar is an hour old on a 15 minute chart
    render(<MarketGrid />);
    await settle();
    expect(tile(0).getByText(/No new bar · Last bar Wed 10:00 ET/)).toBeTruthy();
  });

  it("a fresh bar during market hours is not marked", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-18T16:00:00Z"));
    answerWith(() => series([100, 101], "2026-11-18T15:50:00Z"));
    render(<MarketGrid />);
    await settle();
    expect(tile(0).queryByText(/No new bar/)).toBeNull();
    expect(tile(0).getByText(/Last bar Wed 10:50 ET · 10 min ago/)).toBeTruthy();
  });

  it("says it is not streamed", async () => {
    render(<MarketGrid />);
    await settle();
    expect(screen.getByText(/not streamed or synchronised/)).toBeTruthy();
    expect(screen.getByText(/no chart claims to be live/)).toBeTruthy();
  });
});
