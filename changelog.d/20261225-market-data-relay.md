## Unreleased — market data for the Contabo backend, without giving it the internet

- A small separate relay lets the backend reach a fixed list of public data sites (Yahoo Finance and SEC filings) and nothing else. It cannot reach a broker, holds no password and cannot read the traffic.
- Not active yet: the relay is its own Coolify app, and the backend starts using it when its container is next replaced.
- `deploy/contabo/TRADING_ACTIVATION_DESIGN.md` records what keeps trading off today and the proposed way to turn it on and off.
