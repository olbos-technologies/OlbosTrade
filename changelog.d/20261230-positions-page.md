## Unreleased — the Positions page says whether orders can be sent

- The execution bar and the status row say "Trading OFF" when the server cannot send orders, whatever mode is selected, and say so when that is not known. "Auto-executing" appears only when orders can really go out. A mode that could not be read no longer shows as Manual.
- Each stock position shows Long or Short, the latest price, its stop and target, and how far the price is from the stop. The summary adds the result if every stop is hit, only when the broker's orders are confirmed and cover every position.
- Phone labels no longer run into the values in the desktop orders table ("SymbolAMZN"), "Entry Credit" is now "Entry", and dollar amounts have thousands separators.
- `GET /api/trade-desk/execution-mode` adds `broker_writes_enabled`. No change to orders, limits or how trading is turned on.
