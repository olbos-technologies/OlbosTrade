## Unreleased — closing positions and manual orders work again

- Closing a position no longer fails with "already resting" when IBKR has stopped linking its take-profit to the original entry. The take-profit is recognised by its shared group with the stop.
- Manual market orders are sized from the current price, so the risk check can judge them instead of refusing every one. With no price available they are still refused.
- A manual limit order is sent at exactly the price typed, once, and is cancelled if it does not fill in time. It used to be moved to the live price.
- After a slow answer from IBKR, full account reads recover by themselves with a new connection. This happens only while trading is off.
- No migration and no new settings.
