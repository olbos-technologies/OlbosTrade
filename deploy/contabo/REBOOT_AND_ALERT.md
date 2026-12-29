# After a server reboot, and the "OlbosTrade is down" alert

OlbosTrade does not start by itself after a reboot (owner decision D2): the firewall around the Gateway is gone, and nothing may reach the
broker before it is back. Stops and take-profits stay at IBKR in the meantime.

## Start it again (root, in a terminal)

    bash deploy/contabo/after_reboot_start.sh <production app id in Coolify> <dashboard container>

Log out of the IBKR app and website first. The script asks for these words: `RECOVER`; `APPROVE`, only when the approval of the Coolify
containers has to be renewed; then `REPLACE`, `RESTART`, `ORDERS`, `INSTALL` and `START`. Do not open Coolify. It ends with
`RESULT: olbostrade_running` and trading off. If it says `STOPPED`, read the reason; running it again starts from the beginning.

`APPROVE` is offered only when the containers, images, permissions and cron file are the ones approved before. A Docker restart alone can
change the settings fingerprint, and then the approval no longer matches.

If only the Gateway stopped, without a reboot, use `gateway_restart.sh`.

## The alert

The server cannot report that it is off. `app_alert.sh` checks every 5 minutes that the app, its IBKR connection and the dashboard work,
and only then sends a sign of life to healthchecks.io. When the signs stop, healthchecks.io writes to you. The signal carries no name,
account or position.

1. On healthchecks.io, create a check with a period of 5 minutes and a grace time of 20 minutes, and copy its ping URL. Give it a
   neutral name.
2. `bash deploy/contabo/app_alert.sh setup <backend container> <frontend container> <dashboard container>` and paste the URL.
3. `olbos-app-alert test` and wait for the message. An alert that was never received is not an alert.

`olbos-app-alert status` shows what is wrong now and the last changes. An update takes OlbosTrade down on purpose, so expect an alert when
one takes longer than about 25 minutes. The alert does not watch positions, orders or the daily backup.
