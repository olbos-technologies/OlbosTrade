# Market data and trading on Contabo (built and rehearsed in a lab; NOT in use on the server)

Status, 25 December 2026: Contabo watches the paper account. Everything below is built and none of it is deployed. Each step on the
server needs the owner's approval.

## What keeps trading off today

| # | Lock | Where |
|---|---|---|
| 1 | `EXECUTION_ENABLED=false`: the broker object is read-only | backend container |
| 2 | `BROKER_WRITES_ENABLED=false`: every write call and message is refused | backend container |
| 3 | The start command refuses unless 1 and 2 are exactly `false` | backend container |
| 4 | Writes on while `/etc/olbos/gateway-manual-start` exists: the backend refuses to start | host file |
| 5 | `READ_ONLY_API=yes`, required by the container's own checks and by the startup gate | Gateway container |
| 6 | The firewall, release and start checks refuse unless 1 and 2 are `false` and the file in 4 exists | host tools |
| 7 | Manual mode, the kill switch and the risk limits | application |

Flipping 1 to 5 by hand would leave a system that trades but cannot restart its Gateway, because of 6. The Gateway does stop: another
IBKR sign-in ends its session. So the switch has to work with the restart, not against it.

## The switch

**One root-owned approval file on the host decides, and the backend reads it at every write.**

- `BROKER_WRITES_ENABLED` gets one more accepted value, `host-approval`. It means: off, unless `/etc/olbos/trading-approval` is present,
  root-owned, not writable by others, unexpired and names this exact backend container. Missing, unreadable or malformed means off.
- Turning trading **off** is deleting that file. It takes effect at the next write, with no restart and no lost watching.
- A recreated backend has a new identity, so an old approval never carries over to it.
- The host tools (6) accept `host-approval` only while the approval file is absent. So every Gateway start still happens with trading
  off, and turning it on is always a separate, later act.
- `gateway_restart.sh` always removes the approval first. With `--trading-capable` (types `ORDERS`) it records the owner's choice in
  `/etc/olbos/gateway-trading-capable` and creates the Gateway with `READ_ONLY_API=no`; without the option it creates a read-only one.
  The gate refuses a container that does not match the recorded choice.
- `gateway-manual-start` keeps its meaning (the Gateway is started by hand). It stops being a veto only for `host-approval`, whose own
  file replaces it; `true` stays vetoed on this host.
- Locks 7 are untouched. The first activation starts in Manual mode.

**Turning it on** (`a0-login.sh`, then `trading_switch.py on --backend <name> --days 7`, types `TRADE`) is refused unless, at that moment:
the reconciliation is authoritative, every position has a full stop at the broker,
market data is fresh, the kill switch is readable, the mode is Manual and the account is the expected paper account.

**Turning it off** (`trading_switch.py off --backend <name>`) has no condition. Orders already at the broker stay there. While trading is off
the application also cannot cancel or close anything, and the kill switch cannot cancel or flatten: use the broker's own app.

**Not changed by this:** live trading. The account and trading mode stay pinned to paper.

## Replacing the backend container

Both parts need one replacement of the backend container (new settings, new image). Its identity is part of the installed firewall, so:

1. `backend_replace_begin.sh <backend> <database>` (types `REPLACE`): backs up the database, stops the Gateway, blocks the private
   network and removes the installed firewall with `ibkr_compatibility_retire.py`;
2. the owner redeploys the production app once in Coolify;
3. `gateway_restart.sh <backend> --install-firewall` (types `RESTART`, `INSTALL`, `START`): installs the firewall for the new backend
   and starts a new Gateway;
4. the dashboard app is restarted, because it looks up the backend's address when it starts.

The older `ibkr_compatibility_recover.py` cannot do step 1 here: it needs the original Gateway container and unchanged Docker rules.
Both scripts can be repeated after a failure. Between 1 and 3 nothing is watched; orders at the broker are unaffected. There is no
return to the old container: if the new backend fails, fix and redeploy it. The backup covers the database.

## Order of work

| Step | Content | State |
|---|---|---|
| T1 | Market data relay and the backend setting that names it | built, not deployed |
| T2 | Backend replacement procedure, tested end to end in the lab | built, not yet used on the server |
| T3 | `host-approval` in the write guard, host tools and restart script, with negative tests | built, not used on the server |
| T4 | `trading_switch.py`: checks, on, off, status | built, not used on the server |
| T5 | Owner's drill on the paper account: on, one small order, fill, protective stop, cancel, off, restart | needs approval |

Known limits: the relay's data comes from Yahoo Finance, which is unofficial, can be delayed and can block a server's address; the
application must keep showing stale data as stale. An IBKR sign-in elsewhere still stops the Gateway, and with it any trading.
