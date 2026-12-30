## Unreleased — what a customer can open follows their plan

- One list, `backend/app/services/features.py`, says for every customer feature which plan includes it, whether it still needs approval, and which addresses it opens. The server checks it on every request, and the menu is built from the same answer.
- Free opens market data, charts, news and the journal. Pro adds performance and unusual options activity. A page that needs a higher plan says which one.
- Signals, scanners, forecasts, broker connections and every kind of order stay closed on every plan until they are approved. Paying, a plan changed by hand and the operator key do not open them.
- Plans are still set by hand; there is no billing in this change. Nothing changes for the operator. No database change and no new settings.
