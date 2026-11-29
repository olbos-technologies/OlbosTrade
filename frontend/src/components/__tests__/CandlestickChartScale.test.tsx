/**
 * The chart's price-axis mode: logarithmic or linear, auto-scaled or left where it is. A chart that is not
 * given either option must not touch the axis at all (so every existing chart is unchanged), and a chart
 * that is rebuilt for a new indicator selection must put the mode back, because a new chart starts with the
 * library's defaults.
 */
import React from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cleanup, render } from "@testing-library/react";

const applyOptions = vi.fn();
const mockSeries = { setData: vi.fn(), createPriceLine: vi.fn(() => ({})), removePriceLine: vi.fn(), priceScale: vi.fn(() => ({ applyOptions: vi.fn() })) };
const mockPane = { addSeries: vi.fn(() => mockSeries), setStretchFactor: vi.fn() };
const mockTimeScale = { fitContent: vi.fn(), getVisibleLogicalRange: vi.fn(() => null), setVisibleLogicalRange: vi.fn() };
const priceScale = vi.fn((_id: string) => ({ applyOptions }));
const mockChart = {
  addSeries: vi.fn(() => mockSeries), addPane: vi.fn(() => mockPane), panes: vi.fn(() => [mockPane]), remove: vi.fn(),
  timeScale: vi.fn(() => mockTimeScale), priceScale,
};

vi.mock("lightweight-charts", () => ({
  createChart: vi.fn(() => mockChart),
  CandlestickSeries: "CandlestickSeries", HistogramSeries: "HistogramSeries", LineSeries: "LineSeries",
  PriceScaleMode: { Normal: 0, Logarithmic: 1, Percentage: 2, IndexedTo100: 3 },
}));

import CandlestickChart, { type ChartBar } from "../CandlestickChart";

const bars: ChartBar[] = Array.from({ length: 30 }, (_, i) => ({
  timestamp: new Date(Date.UTC(2026, 7, 14, 13, 30) + i * 15 * 60000).toISOString(), open: 100 + i, high: 101 + i, low: 99 + i, close: 100.5 + i, volume: 1000,
}));

afterEach(() => { cleanup(); applyOptions.mockClear(); priceScale.mockClear(); });

describe("price-axis mode", () => {
  it("a chart given neither option never touches the axis", () => {
    render(<CandlestickChart bars={bars} levels={[]} />);
    expect(priceScale).not.toHaveBeenCalled();
    expect(applyOptions).not.toHaveBeenCalled();
  });

  it("logScale asks for the logarithmic mode on the right axis, and linear turns it back", () => {
    const { rerender } = render(<CandlestickChart bars={bars} levels={[]} logScale autoScale />);
    expect(priceScale).toHaveBeenCalledWith("right");
    expect(applyOptions).toHaveBeenLastCalledWith({ mode: 1, autoScale: true });
    rerender(<CandlestickChart bars={bars} levels={[]} logScale={false} autoScale />);
    expect(applyOptions).toHaveBeenLastCalledWith({ mode: 0, autoScale: true });
  });

  it("autoScale off is passed through", () => {
    render(<CandlestickChart bars={bars} levels={[]} logScale={false} autoScale={false} />);
    expect(applyOptions).toHaveBeenLastCalledWith({ mode: 0, autoScale: false });
  });

  it("giving only one option fills the other with the plain default, never leaves it undefined", () => {
    render(<CandlestickChart bars={bars} levels={[]} logScale />);
    expect(applyOptions).toHaveBeenLastCalledWith({ mode: 1, autoScale: true });
    cleanup(); applyOptions.mockClear();
    render(<CandlestickChart bars={bars} levels={[]} autoScale={false} />);
    expect(applyOptions).toHaveBeenLastCalledWith({ mode: 0, autoScale: false });
  });

  it("a chart rebuilt for a new indicator selection gets the mode again", () => {
    const { rerender } = render(<CandlestickChart bars={bars} levels={[]} logScale autoScale indicators={["ma20"]} />);
    applyOptions.mockClear();
    rerender(<CandlestickChart bars={bars} levels={[]} logScale autoScale indicators={["ma20", "rsi"]} />);
    expect(applyOptions).toHaveBeenCalledWith({ mode: 1, autoScale: true });
  });
});
