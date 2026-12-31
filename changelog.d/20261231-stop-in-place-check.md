## Unreleased — "Stop in place" means a stop that would close the position

- A stock counts as protected only when a working stock order on the closing side covers all of its shares. An option order on the same ticker, an order on the wrong side, or one being cancelled no longer counts.
- A stop for only some of the shares now reads "Stop covers only part". Options, and positions whose direction is not recorded, read as unconfirmed when a stop exists on the ticker, because it cannot be matched to the position.
- `GET /api/portfolio/open-orders`: each entry in `positions_without_stop` adds `asset_type` and `reason`, and `protected_tickers` lists only tickers whose every open position is fully covered. Read-only: no change to orders, limits or stops.
