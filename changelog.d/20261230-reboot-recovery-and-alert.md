## Unreleased — one command after a server reboot, and an alert when OlbosTrade is down

- `deploy/contabo/after_reboot_start.sh` brings OlbosTrade back after a reboot: it blocks the private network, starts the existing containers, reinstalls the firewall and signs in to the IBKR paper account. The owner still types every approval, and trading is off afterwards. Nothing starts by itself after a reboot, as before.
- `deploy/contabo/app_alert.sh` checks OlbosTrade every 5 minutes. An outside service writes to the owner when it stops answering, also when the whole server is off. It is off until it is set up; see `deploy/contabo/REBOOT_AND_ALERT.md`.
- A Docker restart no longer invalidates the approval of the Coolify containers: empty DNS settings are read the same whether Docker reports none or an empty list.
- No change to risk limits, order paths or the database.
