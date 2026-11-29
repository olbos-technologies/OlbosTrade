# Third-party notices

This file records attribution notices that a licence asks us to carry. It lists the notices the product must show; it
is not a complete bill of materials (the dependency lists are in `backend/requirements.txt` and `frontend/package.json`).

## TradingView Lightweight Charts™

The charts in the terminal are drawn with **TradingView Lightweight Charts™**.

> Copyright (c) TradingView, Inc. Licensed under the Apache License 2.0
> (https://www.apache.org/licenses/LICENSE-2.0). https://www.tradingview.com/

The library's licence asks for its attribution notice and a link to https://www.tradingview.com/ on a page of the product
that users can reach. The library draws a small logo on each chart that satisfies the link requirement by itself, and its
documentation allows that logo to be switched off when the requirement is met another way.

**How we meet it.** The logo is switched off on our charts (`attributionLogo: false` in
`frontend/src/components/CandlestickChart.tsx`) and the credit **"Charts: TradingView Lightweight Charts™"**, linking to
https://www.tradingview.com/ with the notice above as its tooltip, is shown by `frontend/src/components/ChartCredit.tsx` in:

1. the terminal's status bar at the bottom of the screen (tablet and desktop), and
2. the foot of the navigation menu when its labels are shown (the desktop sidebar and the phone's menu, which is the one
   place on a phone where the status bar is hidden).

`backend/tests/test_chart_attribution_guard.py` fails if the logo is switched off without that credit being wired in. If
the credit is ever removed, switch the logo back on.

Whether this arrangement fully satisfies the licence for the way the product is distributed is the owner's call; if in
doubt, leave the library's logo on or ask counsel.
