## Unreleased — the desk's capital and loss limits on Contabo

- The production setup on Contabo now carries the desk's capital (100,000 equity and 25,000 options) and the charter's 5% daily, 10% weekly and 20% monthly loss limits. Before this it used the built-in defaults, so losses were measured against 25,000 and new trades were blocked too early.
- New trades stop after 5 losses in a row, a 20% drop from the peak, or 10 trades in a day (owner decision). Paper visibility mode stays off, so weaker signals are not accepted.
- The crypto scan is off and the same-day options recorder is on, as before the move. `PROD_OPERATOR_ORGANIZATION_ID` (optional) names the account that owns automatic entries.
- Needs one new Coolify value, `PROD_TRADING_CAPITAL_ANCHOR`; the deployment refuses to start without it. `PROD_KILL_SWITCH_RESET_CODE` is optional; without it an engaged kill switch cannot be released from the app. No migration.
