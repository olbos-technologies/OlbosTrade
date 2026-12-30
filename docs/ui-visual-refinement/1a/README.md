# Visual refinement 1A — typeface only

Base: `4591a64f6c5a2c9fae2f42a81d207ceb9a4687e7` (PR #425 merged).
The same synthetic, read-only browser fixture produced both sets of screenshots.
No real account, credentials, balances, orders or server traffic were used. The
viewport height is 1000 CSS pixels. Existing scrollable sections can contain
content below the captured viewport; the capture is not a complete inventory of
all conditional component states. Some panels show unavailable data intentionally
because unmatched requests fail closed. Clock/read-age text may vary across runs.

| Page | Width | Before | After |
| --- | ---: | --- | --- |
| Dashboard | 1440px | [Before](before/dashboard-1440.png) | [After](after/dashboard-1440.png) |
| Dashboard | 390px | [Before](before/dashboard-390.png) | [After](after/dashboard-390.png) |
| Trade Desk | 1440px | [Before](before/trade-overview-1440.png) | [After](after/trade-overview-1440.png) |
| Trade Desk | 390px | [Before](before/trade-overview-390.png) | [After](after/trade-overview-390.png) |
| Positions | 1440px | [Before](before/trade-positions-1440.png) | [After](after/trade-positions-1440.png) |
| Positions | 390px | [Before](before/trade-positions-390.png) | [After](after/trade-positions-390.png) |
| Risk Center | 1440px | [Before](before/risk-heat-1440.png) | [After](after/risk-heat-1440.png) |
| Risk Center | 390px | [Before](before/risk-heat-390.png) | [After](after/risk-heat-390.png) |
| Signals | 1440px | [Before](before/equity-1440.png) | [After](after/equity-1440.png) |
| Signals | 390px | [Before](before/equity-390.png) | [After](after/equity-390.png) |
| Chart | 1440px | [Before](before/markets-chart-1440.png) | [After](after/markets-chart-1440.png) |
| Chart | 390px | [Before](before/markets-chart-390.png) | [After](after/markets-chart-390.png) |

## Observed text reflow

- Mobile Dashboard: the existing session guidance fits on one line after the
  font change instead of two.
- Desktop Dashboard: the broker-holdings caveat wraps less, and the protection
  review action fits more fully into the visible area.
- Mobile Positions: the existing stop warning and read-age text fit more
  compactly.
- Signals: text metrics in the existing cards and rows change naturally with
  the font; no spacing or layout declarations were changed.
- Existing responsive menus/drawers and intentional inner table scrolling are
  unchanged. The automated check measures sideways overflow of the page, not
  every possible conditional warning or arbitrarily long value.

## Verification scope

Production Vite build; local Chromium 158 (the standard Playwright Chromium
download was blocked, so a temporary external executable was used without
changing repository dependencies). The before captures used the unmodified
base build. All six pages are tested at 390, 768, 1440 and 1920 px.
Computed-style checks cover headings, table numbers, buttons, ticker text, the
user menu and chart indicator dialog, plus a successful local Inter font
response and loaded font face. Canvas-drawn chart text was not restyled.
Public font definitions and the Cimphawng override remain as before.
No live services, real broker account, Safari or Firefox were tested.
