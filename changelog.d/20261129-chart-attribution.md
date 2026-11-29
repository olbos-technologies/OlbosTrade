## Unreleased — Chart logo removed; the licence credit moves to the shell

- The small TradingView logo the charting library draws in the corner of every chart is switched off (`attributionLogo: false`).
- The library's licence asks for its attribution notice and a link to tradingview.com on a page users can reach, and its documentation allows the logo to be switched off when that is met another way. So the credit **"Charts: TradingView Lightweight Charts™"** (a link to https://www.tradingview.com/, with the copyright and "Apache License 2.0" notice as its tooltip) now appears in the terminal's status bar at the bottom of the screen and at the foot of the navigation menu, which is also the phone's menu (the status bar is hidden on phones). The notice and arrangement are written down in `docs/THIRD_PARTY_NOTICES.md`.
- A backend guard test (`test_chart_attribution_guard.py`) fails if the logo is off while the credit is no longer wired into the shell, so the attribution cannot be lost by accident. If the credit is ever removed, switch the logo back on.
- Whether this arrangement fully satisfies the licence for how the product is distributed is the owner's call; leaving the logo on is the zero-risk option.
- Frontend only: needs a frontend rebuild; no backend restart, no migration, no new environment variables.
