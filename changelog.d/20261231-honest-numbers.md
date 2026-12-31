## Unreleased — missing numbers no longer look like real ones

- The status strip, desk header and overview now count today's loss against the daily limit. They read the loss with the wrong sign, so they always showed 0% used and a full risk budget. Display only: the guardrails that block trades use their own figure and were not affected.
- Risk page: when the broker cannot be read, the account value says UNAVAILABLE instead of showing the configured starting capital. When a trading limit applies, the figure is labelled "Trading capital (limited)" with the IBKR account beside it.
- P&L tab: commission and slippage were made-up estimates and are gone, with the "gross" figure built on them. A close with no known P&L shows a dash and is left out of the total, and a failed read says so.
- Greeks: zeros sent when there was nothing to total read as unavailable, gamma is gone because it was never calculated, and a note appears when options are held but no option Greeks were received.
- Guardrail rules: a gain no longer counts against a loss limit, and a value or limit the server did not send is unverified instead of OK.
- `GET /api/paper-trade/history`: `pnl` and `pnl_pct` are null when unknown. They were 0.
