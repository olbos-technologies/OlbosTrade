## Unreleased — an owner's switch for paper trading on Contabo

- `deploy/contabo/trading_switch.py` turns paper trading on for a limited time or off at once, without restarting anything. Turning it on requires a confirmed paper account, a stop on every position, Manual mode, a released kill switch and recent market data. Turning it off has no conditions.
- Restarting the Gateway always turns trading off first, and a Gateway that accepts orders has to be asked for explicitly.
- Off is the default everywhere. Live trading is not reachable this way.
