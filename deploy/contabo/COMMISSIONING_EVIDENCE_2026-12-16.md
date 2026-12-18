# Contabo commissioning evidence — 2026-12-16 (steps 1–6 and 9)

Redacted evidence record. It authorises nothing and contains no secrets, account
identifiers, hostnames of credentials or row contents. Hetzner remained the sole
authoritative and execution instance throughout. No DNS change, IBKR login, execution
enablement, order or protective-stop change took place. The gateway startup lock was
not touched.

## 1. Server records (read-only)

**Hetzner** (08:33 UTC): deployed commit `ffec960a5c8e4526b09b18d1096661e59cfdc16d` (branch
`main`), Alembic `0049`, database 428 MB. Frontend, backend (healthy), gateway, Caddy and
database containers up; backend 421 MiB, gateway 1.5 GiB, database 205 MiB. 4 CPUs, 2.8 of
7.6 GiB RAM used, disk 40 %.

**Contabo** (08:35 UTC): 6 CPUs, 11 GiB RAM with 8.1 GiB available, swap 1.6 of 4.0 GiB in
use, disk 23 %. Shared host with Coolify and other unrelated applications.

## 2. Production DB-only resource

Container `nriucspkld07ozx9bbzqlxk6-db-1` (`postgres:16-alpine`, healthy, 512 MB limit,
`privileged=false`, `restart=no`, no port bindings) mounts the pinned volume
`olbostrade_contabo_prod_pgdata`, holds 0 tables, and is attached **only** to
`nriucspkld07ozx9bbzqlxk6_isolated` (`internal=true`, bridge, this one container).
`olbostrade_contabo_prod_models` is empty. Both volumes are distinct from the rehearsal
volumes. Three scratch rehearsal containers are all `--network none` with no ports.

## 3–5. Coolify configuration (UI, secrets hidden)

Repository `olbos-technologies/OlbosTrade`, branch `main`, commit `HEAD` (**not pinned; pin
before commissioning**). Compose `/docker-compose.coolify.prod.yml`, Raw (deploy file as-is),
predefined network "stack network only", auto deploy "manual deployments only", previews
disabled, no public domain. Six runtime-only variables present (DB password, operator key,
proxy secret, dashboard user and password, commission approval). No broker, Alpaca, email or
AI credentials. Environment values hidden in logs. The commission-approval value must read
`no` until the reviewed commissioning run.

## 6. Compose validation

`docker compose config --quiet` passes for `docker-compose.coolify.prod.yml` and
`docker-compose.coolify.yml` with dummy values (temporary file, removed). Effective
production config: all services on the single internal `isolated` network, no published
ports, backend and frontend in the `commission` profile, `restart: no`, external volumes
pinned.

## 9. IBKR image and offline preflight (no credentials, no login, no network)

- Pinned image `ghcr.io/gnzsnz/ib-gateway@sha256:827d7a5b…85a3f2` pulls on Contabo
  (registry reachable), `amd64`, `linux`, created 2026-05-28, user `1000:1000`
  (`ibgateway`), Cmd `/home/ibgateway/scripts/run.sh`, no Entrypoint.
- **The Hetzner production gateway runs exactly this digest** (the `:stable` tag there
  resolves to it, and the container's image ID equals it).
- Preflight script extracted from the compose file, SHA-256 `a4b19927…1b3f4b` after `$$`
  unescaping, run with `--network none`, dropped `NET_ADMIN`/`NET_RAW`, no-new-privileges,
  IPv6 disabled, entrypoint overridden (vendor startup never invoked). Results:
  approval left at default → rejected `approval`; read-only off → `read-only`; live mode →
  `trading-mode`; no file → `password-file`; empty file → `password-file`; mode 644 →
  `password-permissions`; root-owned 0600 → `password-file`; **valid dummy owned by uid 1000
  with mode 0600 → "preflight passed; unconditional startup lock remains", exit 1**.
- **Finding:** the real password file must be owned by uid 1000 with mode 0400 or 0600; a
  root-owned 0600 file is unreadable by the gateway user (bind mounts do not remap
  ownership). Locally the eight rejection paths of the script were also checked.
- No leftover containers. Dummy files to be removed (`/root/olbos-migration/ops4-lab`).

## Not done / open

- Network enforcement (egress tables, DNS capture, cold reload/restart) was **not** run on
  Contabo: OPS-4.2 forbids installing the tables on a production host, and the shared host
  runs other applications. The offline lab runs in CI (`backend-tests`) and could not be
  run in the Claude sandbox (no access to the host network namespace). To be done on a
  disposable VM.
- Step 7 (commissioning start on an empty database, execution disabled) not started;
  needs the commit pinned, Codex clearance of the shared resource, and owner go.
- Step 8 restore rehearsal: done 2026-12-16 at revision 0049 (see
  `REHEARSAL_2026-12-15.md`).
- Step 11: OPS-4 activation blockers remain with Codex's draft #322 and its later PRs;
  independent review of any change is required.
- Gateway egress allowlist, secret-file provisioning and ownership, resource headroom
  during commissioning (swap in use on the shared host), and rollback readiness to be
  re-verified at the window.

## Addendum 2026-12-18 — the gateway pin in section 9 is superseded

IBKR retired Gateway 10.45.1g (the `827d7a5b…` image recorded above) on or before
2026-12-18; it can no longer log in. The Hetzner gateway was replaced with 10.50.1l
(linux/amd64 manifest `5b91c20f…`), and the Contabo candidate now pins that
digest. The facts in section 9 about the image's user, Cmd and registry
reachability were true of the old digest and are re-verified only for the new one
by the offline preflight in `IBKR_HANDOVER.md`. This record is otherwise unchanged.

