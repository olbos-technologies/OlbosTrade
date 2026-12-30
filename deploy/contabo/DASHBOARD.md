# Contabo dashboard (separate Coolify app; not deployed)

`docker-compose.coolify.dashboard.yml` serves the production dashboard over HTTPS. It is its own Coolify app because Coolify recreates
every container of an app it deploys, and the Gateway's approvals bind the running backend container. **Deploy it only after the cutover
readiness gate (C14) has passed**, on the owner's separate approval. It changes nothing in the production app.

| Coolify page | Setting | Value |
|---|---|---|
| Git Source | Branch / commit | `main` / the deployed commit |
| General | Docker compose location | `/docker-compose.coolify.dashboard.yml` |
| General | Domains | empty (the file defines its own route) |
| Advanced | Compose deployment / Predefined network / Auto deploy | Raw / does not connect / manual only |
| Environment (Runtime, Production) | `DASH_LOGIN` | `basic` (browser popup) or `cloudflare` (Cloudflare Access) |
| | `DASH_USER`, `DASH_PASS` | the popup's login; required for `basic`, ignored for `cloudflare` |
| | `DASH_PROXY_SECRET` | the same value as the production app's `PROD_PROXY_SECRET` |
| | `DASH_HOST` | the public hostname |
| | `DASH_APP_NETWORK` | the production app's internal network, `nriucspkld07ozx9bbzqlxk6_isolated` |

**Check** (on Contabo, once DNS points here). Only Cloudflare's addresses are served, so a request straight to the server must get `403`:

```bash
curl -sk -o /dev/null -w '%{http_code}\n' --resolve trade.olbos.us:443:127.0.0.1 https://trade.olbos.us/
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' https://trade.olbos.us/     # 401 = popup, 302 = Cloudflare Access
diff <(curl -fsS https://www.cloudflare.com/ips-v4 | sort) <(grep -oP 'sourcerange=\K[^"]+' docker-compose.coolify.dashboard.yml | tr , '\n' | sort) && echo same
```

**Order for Cloudflare Access:** create and test the Access application while `DASH_LOGIN=basic`, and only then set `cloudflare` and redeploy.
If Access is ever removed, set `basic` first. The address list does not stop a request sent through somebody else's Cloudflare account; the
application's own sign-in still applies to it.

Then record the old DNS records and point the hostname at Contabo (owner's step). The certificate is issued only once the name reaches
this server, so the first minutes may show a certificate error. Check that `https://` works before signing in.

- If the backend container is ever recreated, restart this app: nginx resolves the backend's address when it starts.
- After a server reboot this app starts by itself; the backend and Gateway do not (see `REBOOT_AND_ALERT.md`).
- It is a view and control surface only. Trading stays off: it is decided by the backend's own settings, not here.
- Deploying or removing this app changes Docker's own firewall rules, because Coolify gives each app a network. The running Gateway is
  unaffected; its next start must use `gateway_restart.sh`, which shows those rules for review.
- "Predefined network" may read "Use the stack network only": that is the "does not connect" setting.
