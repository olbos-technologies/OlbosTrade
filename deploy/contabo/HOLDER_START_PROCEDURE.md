# Holder-only start procedure (existing Contabo VPS) — DRAFT, for owner and independent review

Nothing here has been run. Every step is the owner's, at the keyboard, one at a time. The Gateway is **never** started by this procedure; the
unconditional startup lock, `BROKER_WRITES_ENABLED=false`, the manual-start marker and every owner approval stay exactly as they are. No step cancels,
modifies or creates an order, and none touches Hetzner, the Coolify applications, the Contabo production database or the kill switch.

## What "holder-only start" means

The Gateway is designed to join the network namespace of an idle **holder** container (`ibkr-namespace-holder`): an unprivileged `sleep`,
no capabilities, no mounts, read-only root filesystem, `restart: "no"`, from the pinned image with the vendor entrypoint replaced. The holder
owns the broker and egress attachments. The namespace-local firewall table can only be installed into a namespace that exists, so the holder has to
be running before `firewall_apply.py` can plan or apply anything. Starting the holder is therefore the first live step, and it starts **no vendor
code** and opens **no connection**.

What it gives us, as evidence: the two dedicated bridges with a real attached endpoint, the holder's pid and kernel namespace identity, and a
fresh read of the `br_netfilter` facts with the bridges present (the earlier read, on `f1cd7a00`, was taken before any bridge existed).

What it does **not** give us, and must not be read as: any network policy (it is installed later, by the firewall tool); a login; permission to start
the Gateway or the backend; a cutover step.

## Residual risk of the window, stated plainly

From the holder's start until the firewall tool has applied the three tables there is no namespace-local policy and no host guard on the egress bridge
(`olbosibkr1` is deliberately not `--internal`). The only process in the holder is `sleep`; it has no listener, no DNS (`dns: 127.0.0.1`) and no
credentials; IPv6 is disabled by sysctl. The window is therefore a configuration risk (a wrong compose file), not a traffic risk, which is why steps 5
and 6 verify the effective configuration of the created holder before it is started, and why the stop rule below is one command.

## Stop rule (applies at every step)

Any output that is not exactly what the step says: stop, run nothing further, and send me the output. If the holder is running and anything looks wrong:
`docker stop ibkr-namespace-holder` (it holds nothing; stopping it loses nothing). Never remove a network, volume or container as a reaction: removal
needs its own authorisation. Never run `docker compose up`, `docker compose start`, `docker compose run` or `docker start ibkr-gateway`.

## Steps

**Step 1 — baseline (read-only).** From a fresh clone of `main`, record the commit and these two outputs; they are the "before" the rest is compared with:

```bash
set -euo pipefail
cd /root && rm -rf olbos-holder-start && git clone --depth 1 https://github.com/olbos-technologies/OlbosTrade /root/olbos-holder-start
cd /root/olbos-holder-start
git rev-parse HEAD
python3 deploy/contabo/gateway_startup_gate.py audit || true
python3 deploy/contabo/g4_host_netfacts.py || true
```

Expected: the audit still shows only the failures already recorded (the Coolify proxy/sentinel socket and host-pid peers, `mcfinancial-app-1`'s read-only
bind, the `staticroute` boot entry, until the owner approves their exact identities). A failure that is **new** compared with the recorded run is a stop.

**Step 1a — the quarantine must be verified before anything is created (read-only).** Before any container that can join a dedicated bridge is created or started, this must end
with `RESULT: verified_present`; it exits non-zero otherwise. Anything else is a stop: do not create, attach or start anything. Installing the quarantine is a
separate act, disabled in this revision (`quarantine_apply.py install`), so **this procedure cannot proceed until that is approved and done**. A past success
(including a boot unit's) is not current evidence: run it again immediately before step 7.

```bash
set -euo pipefail
cd /root/olbos-holder-start
python3 deploy/contabo/quarantine_apply.py status
```

**Step 2 — choose two unused subnets (read-only).** The two networks need reviewed IPv4 subnets that overlap nothing else on this shared host:

```bash
set -euo pipefail
docker network ls -q | xargs -r docker network inspect -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'
ip -4 route
```

Write the two chosen subnets (`<broker-subnet>`, `<egress-subnet>`) and the two addresses you will give the Gateway (`PRIVATE_GATEWAY_IP`, inside the broker subnet) and
the backend (`PRIVATE_BACKEND_IP`, inside the broker subnet, different) into your notes. Do not reuse any subnet from the output above.

**Step 3 — create the two networks.** These are the exact options `IBKR_EGRESS.md` and the validators require; the names and bridge names are fixed:

```bash
set -euo pipefail
docker network create --driver bridge --ipv6=false --internal --subnet <broker-subnet> \
  --opt com.docker.network.bridge.name=olbosibkr0 --opt com.docker.network.bridge.enable_icc=false olbostrade_contabo_broker_private
docker network create --driver bridge --ipv6=false --subnet <egress-subnet> \
  --opt com.docker.network.bridge.name=olbosibkr1 --opt com.docker.network.bridge.enable_icc=false olbostrade_contabo_ibkr_egress
python3 /root/olbos-holder-start/deploy/contabo/g4_host_netfacts.py || true
```

Replace the two `<…-subnet>` placeholders before running. Expected: both networks present with the expected driver, internal flag, IPv6 off, bridge names and
`enable_icc=false`, zero members each. **If the verdict is `BLOCKED`, stop**: `br_netfilter` is applying forward rules to bridged traffic and the private path needs a design
decision (not a host-wide sysctl change on this Coolify host). `NOT_SHOWN_TO_BLOCK` is one fact, not proof.

**Step 4 — prepare the seeded settings volume and the secret file.** The volume name is fixed by the Gateway compose file. Pull the pinned image (its digest is the pin), seed, then verify:

```bash
set -euo pipefail
cd /root/olbos-holder-start
docker pull ghcr.io/gnzsnz/ib-gateway@sha256:5b91c20fcf1f4fd6374ed18e1999ac0947b0824e286425bcc8d01fe4ea6c47bf
python3 deploy/contabo/gateway_settings_seed.py --volume olbostrade_contabo_ibkr_settings
python3 deploy/contabo/gateway_settings_seed.py --volume olbostrade_contabo_ibkr_settings --execute --confirm olbostrade_contabo_ibkr_settings
python3 deploy/contabo/gateway_settings_check.py --volume olbostrade_contabo_ibkr_settings
```

Expected: `dry_run_ok`, then `seeded_verified`, then `RESULT: verified`. The password file is entered by you only and never leaves the host:

```bash
set -euo pipefail
install -d -m 0700 -o root -g root /etc/olbos/secrets
umask 077
read -rs -p 'IBKR paper password: ' IBKR_PW
printf '%s' "$IBKR_PW" > /etc/olbos/secrets/ibkr_password
unset IBKR_PW
chown root:root /etc/olbos/secrets/ibkr_password
chmod 0400 /etc/olbos/secrets/ibkr_password
ls -l /etc/olbos/secrets/ibkr_password
```

Expected: one regular file, `-r--------`, owner `root`, link count 1. Do not paste the password anywhere, including this conversation.

**Step 5 — create (never start) the holder and the Gateway.** `create` builds the containers and starts nothing; the Gateway's own command is the startup lock in any case:

```bash
set -euo pipefail
cd /root/olbos-holder-start
export PRIVATE_GATEWAY_IP=<gateway-ip> OPS4_PAPER_USER=<paper-username> OPS4_PASSWORD_FILE=/etc/olbos/secrets/ibkr_password
docker compose -f docker-compose.coolify.ibkr-isolated.yml --profile paper-handover create
docker ps -a --format '{{.Names}}  {{.Status}}' | grep -E '^ibkr-'
```

Expected: exactly two lines, `ibkr-namespace-holder  Created` and `ibkr-gateway  Created`. `OPS4_HANDOVER_APPROVED` is not set (it defaults to `no`).

**Step 6 — verify the created holder before it runs (read-only).** These are the facts that make the window safe:

```bash
set -euo pipefail
docker inspect -f '{{.Config.User}} | {{json .HostConfig.CapDrop}} | {{json .HostConfig.CapAdd}} | {{.HostConfig.ReadonlyRootfs}} | {{.HostConfig.Privileged}} | {{json .HostConfig.RestartPolicy.Name}} | {{json .Mounts}} | {{json .Config.Entrypoint}} {{json .Config.Cmd}} | {{.Config.Image}}' ibkr-namespace-holder
docker inspect -f '{{json .HostConfig.Dns}} {{json .HostConfig.PortBindings}} {{.HostConfig.NetworkMode}}' ibkr-namespace-holder
```

Expected, exactly: user `65534:65534`; `CapDrop` `["ALL"]`; `CapAdd` null; read-only root `true`; privileged `false`; restart policy `"no"`; mounts `[]`; entrypoint
`["/bin/sh","-c"]` and cmd `["exec sleep 2147483647"]`; image the pinned digest; DNS `["127.0.0.1"]`; no port bindings (`{}` or `null`). Any difference is a stop.

**Step 7 — start the holder, and only the holder:**

```bash
set -euo pipefail
python3 /root/olbos-holder-start/deploy/contabo/quarantine_apply.py status
docker start ibkr-namespace-holder
```

Then wait for health and read the result. Nothing else is started:

```bash
set -euo pipefail
for i in 1 2 3 4 5 6; do s=$(docker inspect -f '{{.State.Running}} {{.State.Health.Status}}' ibkr-namespace-holder); echo "$s"; [ "$s" = "true healthy" ] && break; sleep 5; done
docker ps -a --format '{{.Names}}  {{.Status}}' | grep -E '^ibkr-'
docker top ibkr-namespace-holder
PID=$(docker inspect -f '{{.State.Pid}}' ibkr-namespace-holder)
nsenter -t "$PID" -n ss -ltn
```

Expected: `true healthy`; the holder `Up`, the Gateway still `Created`; one process, `sleep 2147483647`; `ss` lists no listener. Anything else (a second process, any listener,
the Gateway not `Created`) is a stop: `docker stop ibkr-namespace-holder`.

**Step 8 — evidence read (read-only).** This is the useful result of the whole procedure:

```bash
set -euo pipefail
cd /root/olbos-holder-start
python3 deploy/contabo/g4_host_netfacts.py || true
python3 deploy/contabo/gateway_startup_gate.py gate || true
```

Other checks in the gate may also fail; they are listed in the output and sent to me, not worked around. Expected from `g4_host_netfacts`: both networks present, **one member each** (the holder), nft tables still absent, and the `br_netfilter` facts re-read with the bridges present. Expected from the
gate: the holder checks pass (one idle holder, running and healthy, restart policy `no`, identity readable); the namespace-local policy is **not** readable (nothing is installed yet); the
approved-policy file is absent; the audit still carries its known failures; and the gate still ends `REFUSED`. Send me both outputs.

## What this does not solve (a blocker, not a footnote)

The firewall tool cannot plan with the holder alone. `firewall_apply.py` takes a live inventory of **two** endpoints on the broker bridge, backend and Gateway (the holder), and derives each
one's host-side veth, MAC, IP and endpoint id from the kernel. A veth exists only while its container runs. So the backend must be running, attached to `olbosibkr0`, before the firewall can be
planned or applied, yet the backend must not start before the production database has been restored and checked (its startup runs migrations), and it refuses to start with
`PRIVATE_PATH_APPROVED=no`. The veth name also changes at every backend start, so the policy must be applied (or re-applied) after the backend's start, never before.

A sequence that fits every constraint, to be decided and rehearsed on a **disposable** database before it is trusted, is: (1) database restored and checked; (2) holder running (this procedure);
(3) backend started with `PRIVATE_PATH_APPROVED=yes`, execution and broker writes off, marker present; the broker path is inert at that point because nothing listens on the Gateway address
(the Gateway is not running); (4) firewall planned from the live inventory, the owner reviews the plan digest and writes the activation file, then applies; (5) the startup gate and the start
tool, with the owner's activation and 2FA. Step (3) before (4) is a decision for the owner and the reviewers: it leaves the backend running with no broker policy for the minutes in between,
with broker writes off by the R1 guard and nothing to connect to. If that is not acceptable, the alternative is a placeholder container for the backend's role, which needs a reviewed change
(and still needs a re-apply when the real backend takes its place).

Also unimplemented: there is no tool for the holder start itself (steps 6 and 7 are manual by design), and the unlocked Gateway command does not exist.

## Rollback of this procedure

Only the holder was started: `docker stop ibkr-namespace-holder`. The created containers, the two networks and the seeded volume are left in place unless you separately decide to remove them
(removal is its own authorised step; the volume and networks hold no data of value yet, but a removal mistake on a shared host is the thing to avoid). Hetzner, the Coolify applications and the
production database were never touched by any step above.
