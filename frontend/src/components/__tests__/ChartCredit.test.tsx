import React from "react";
import { afterEach, describe, expect, it } from "vitest";
import { cleanup, render, screen } from "@testing-library/react";
import ChartCredit, { CHART_CREDIT_TEXT, CHART_CREDIT_TITLE, CHART_CREDIT_URL } from "../ChartCredit";

afterEach(cleanup);

describe("ChartCredit", () => {
  it("is a link to TradingView that opens safely in a new tab and names the library", () => {
    render(<ChartCredit />);
    const a = screen.getByRole("link", { name: CHART_CREDIT_TEXT });
    expect(a).toHaveAttribute("href", "https://www.tradingview.com/");
    expect(a).toHaveAttribute("target", "_blank");
    expect(a.getAttribute("rel")).toBe("noopener noreferrer");
    expect(CHART_CREDIT_URL).toBe("https://www.tradingview.com/");
    expect(CHART_CREDIT_TEXT).toContain("TradingView Lightweight Charts");
  });

  it("carries the notice and the licence in its tooltip", () => {
    render(<ChartCredit />);
    const a = screen.getByTestId("chart-credit");
    expect(a.getAttribute("title")).toBe(CHART_CREDIT_TITLE);
    expect(CHART_CREDIT_TITLE).toContain("Copyright");
    expect(CHART_CREDIT_TITLE).toContain("TradingView, Inc.");
    expect(CHART_CREDIT_TITLE).toContain("Apache License 2.0");
  });

  it("takes a class and a style from the place it is shown", () => {
    render(<ChartCredit className="x" style={{ fontSize: 9 }} />);
    const a = screen.getByTestId("chart-credit");
    expect(a).toHaveClass("x");
    expect(a.style.fontSize).toBe("9px");
  });
});
