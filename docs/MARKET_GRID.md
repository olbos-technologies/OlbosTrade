# Market grid

**Where:** Markets > Grid (`/terminal/markets/grid`). Two to four charts side by side, each with its **own symbol and
bar interval**, so several instruments can be watched at once. Presentation only: it never changes the execution
mode, risk limits or account, and places no orders.

(Multi-timeframe is the other way round: one symbol on several intervals. Both exist; use Grid to compare symbols and
Multi-timeframe to read one symbol's trend.)

## What it shows

- **Four tiles by default** (SPY, QQQ, AAPL, NVDA on 15 minute bars; just four always-liquid symbols, not a
  recommendation). A selector sets two, three or four; changing it keeps the tiles already chosen and adds default
  symbols that are not already on screen.
- **Per tile:** a symbol box (suggestions come from the shared watchlist; a symbol must pass the same check as
  everywhere else, otherwise the tile says "Not a valid symbol." and sends no request), a bar interval, the last close
  with the change from the previous bar (an arrow and a sign as well as a colour), and **AUTO / LIN / LOG** scale
  toggles and **Maximize**.
- **AUTO** fits the price axis to the bars in view; switching it off leaves the axis where it is. **LIN / LOG** choose a
  linear or logarithmic price scale. Dragging the axis by hand switches the chart library's auto-scale off by itself, and
  the AUTO button does not see that (it shows the last choice you made).
- **Maximize** makes one tile fill the screen. The other tiles stay mounted but hidden, so nothing is refetched or
  rebuilt; **Escape** or **Restore** puts it back. On a phone it fills the screen above the bottom navigation.
- **All intervals…** sets every tile to one bar interval and keeps each tile's symbol and scale.
- **Indicators.** One button applies to every tile. The tiles start light (MA20, MA50, volume) and keep their own saved
  choice (`olbos.grid.indicators`), separate from the Chart page and Multi-timeframe.
- The layout (symbols, intervals, scale choices) is saved in this browser (`olbos.grid.layout`) and validated on read: a
  tile with an invalid symbol is dropped, an unknown interval becomes 15 minutes, and fewer than two valid tiles means the
  default layout.

## Data honesty

- **No "LIVE" badge.** The bars come from the same source as the Chart page and are not streamed; the source can also be
  delayed. Each tile instead says when its newest bar started and how long ago that was ("Last bar Wed 15:45 ET · 10 min
  ago"). During New York regular hours (weekdays 09:30 to 16:00 ET, judged from the clock only; exchange holidays are not
  known), an intraday tile whose newest bar is older than three bar lengths (at least 20 minutes) is marked "No new bar".
  Outside those hours an old last bar is normal and is not marked. Daily and longer bars are never marked.
- **Each chart stands on its own.** A tile whose request fails says so for itself and the others still draw; a tile that
  returns no bars says so; nothing is drawn from made-up data, and a missing price is a dash, never zero.
- Each interval asks for a range that suits it (the same table as Multi-timeframe), all ones the backend serves without
  clamping; if it ever clamps, the tile says so.
- Not synchronised in time or zoom, no drawing tools, no volume profile and no live refresh here (they are on the Chart
  page). Colours: price moves use the same profit/loss colours as the rest of the app; the scale toggles and the age line
  are neutral or amber.

## Layout

Four tiles make a 2x2 grid and three sit in a row from 1280px up; between 760px and 1279px the grid is two columns; at
760px and under each chart takes a row of its own, 400px tall, with finger-sized (44px) controls, and the page scrolls.

## How it works

`pages/MarketGrid.tsx` (the page and its tiles), `chart/gridPrefs.ts` (the saved layout and its validation),
`chart/barFreshness.ts` (the age line), `chart/useChartBarsMany.ts` (one independent request per tile; only what is new is
fetched), and two new optional props on `CandlestickChart`, `logScale` and `autoScale`, which leave the axis alone when not
given, so every other chart is unchanged.
