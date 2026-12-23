## Unreleased — protection checks match the orders IBKR really reports

- Real bracket exits were misjudged: a stop held only for its `trigger`, IBKR's literal `None` adjustment and its echoed trailing price all made a good stop count as unprotected. Those three no longer do; every other restriction still refuses.
- A stop and take-profit of the exact position size in one two-order OCA group of type 3 (what the application's brackets become at IBKR) is now accepted by the attestation, the cutover order screen and the runbook snapshot.
- The authoritative reconciliation route returns the order screen, which the cutover gate requires and nothing produced.
