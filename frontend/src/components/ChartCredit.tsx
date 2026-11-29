/**
 * The attribution for the charting library.
 *
 * The charts are drawn by TradingView's Lightweight Charts™ (Apache License 2.0). The licence asks for its attribution
 * notice and a link to https://www.tradingview.com/ on a page of the product that users can reach. The library's own
 * logo on each chart satisfies the link requirement, and may be switched off only when the requirement is met another
 * way. This is the other way: the credit is shown in the terminal's status bar and at the foot of the navigation menu
 * (which is the phone's menu too), so it is reachable on every screen size. The same notice is in
 * `docs/THIRD_PARTY_NOTICES.md`.
 *
 * Do not remove this component without putting the library's logo back (`attributionLogo` in CandlestickChart).
 */
import React from "react";

export const CHART_CREDIT_TEXT = "Charts: TradingView Lightweight Charts™";
export const CHART_CREDIT_URL = "https://www.tradingview.com/";
export const CHART_CREDIT_TITLE = "Charts use TradingView Lightweight Charts™. Copyright © TradingView, Inc. Licensed under the Apache License 2.0.";

export default function ChartCredit({ className, style }: { className?: string; style?: React.CSSProperties }) {
  return (
    <a
      className={className}
      style={style}
      href={CHART_CREDIT_URL}
      target="_blank"
      rel="noopener noreferrer"
      title={CHART_CREDIT_TITLE}
      data-testid="chart-credit"
    >
      {CHART_CREDIT_TEXT}
    </a>
  );
}
