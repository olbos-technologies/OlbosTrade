# Holder-only start procedure (existing Contabo VPS) — DRAFT, for owner and independent review

**Status 2026-12-20: BLOCKED at step 3's result. Do not run steps 4 to 8.** The owner created the two empty dedicated networks (steps 2 and 3, from the reserved subnets below) and re-read the host
facts: creating the first Docker bridge loaded `br_netfilter` and set all three `bridge-nf-call` sysctls to 1, so `g4_host_netfacts.py` reports `BLOCKED` (the earlier read, before any bridge
existed, was only "not shown to block"). With `br_netfilter` active and Docker's `ICC=false`, traffic between two containers on one bridge goes through the host's FORWARD chain, where our L2 and
inet accept rules cannot open it. A reviewed `br_netfilter`-compatible design and a real-Docker packet lab are needed first (draft PR #377; this procedure does not duplicate its renderer). The empty
networks stay as they are; nothing was started; no global sysctl is changed on this shared host.

Nothing else here has been run. Every step is the owner's, at the keyboard, one at a time. The Gateway is **never** started by this procedure; the
unconditional startup lock, `BROKER_WRITES_ENABLED=false`, the manual-start marker and every owner approval stay exactly as they are. No step cancels,
modifies or creates an order, and none touches Hetzner, the Coolify applications, the Contabo production database or the kill switch.

Reserved addressing (owner evidence of 2026-12-20; not verified by the repository): broker `10.250.240.0/24` with the Gateway at `10.250.240.10` and the backend at `10.250.240.20`, egress
`10.250.241.0/24`. Created networks: broker `b49d4d1e9eda742be78d752378234e6b29a6dae84475da140415ab2b20bc901e` (internal), egress `d5bad69431ff854e883db423d2c7db93bbfc0f2fd23ac805df9cdfc582de2b4c`.
Re-check for overlaps (every routing table, VPN or external reservation, Docker IPAM) immediately before any further use.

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

**Step 1 — baseline (read-only).** In a fresh, uniquely named directory, at the reviewed commit you were given (never "whatever main is today"), record the commit and these two outputs; they are the "before" the rest is compared with:

```bash
set -euo pipefail
COMMIT="<the reviewed main commit you were given, 40 hex characters>"
WORK="$(mktemp -d /root/olbos-holder-start.XXXXXX)"
git clone -q https://github.com/olbos-technologies/OlbosTrade "$WORK/repo"
git -C "$WORK/repo" checkout -q --detach "$COMMIT"
test "$(git -C "$WORK/repo" rev-parse HEAD)" = "$COMMIT"
python3 "$WORK/repo/deploy/contabo/gateway_startup_gate.py" audit || echo "audit exit code $?"
python3 "$WORK/repo/deploy/contabo/g4_host_netfacts.py" || echo "netfacts exit code $?"
echo "WORK=$WORK"
```

Expected: the audit shows only failures already recorded and not yet resolved by the owner's approval file; a failure that is **new** compared with the recorded run is a stop.

**Step 2 — subnets (done 2026-12-20; read-only to repeat).** Reserved as above; to re-check before any further use:

```bash
set -euo pipefail
docker network ls -q | xargs -r docker network inspect -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}'
ip -4 route show table all
ip -o link show
```

**Step 3 — the two networks (already created by the owner on 2026-12-20; recorded here, do not re-run).** These are the exact options `IBKR_EGRESS.md` and the validators require; the names and bridge names are fixed:

```bash
set -euo pipefail
WORK="<the WORK directory printed by step 1>"
docker network create --driver bridge --ipv6=false --internal --subnet 10.250.240.0/24 \
  --opt com.docker.network.bridge.name=olbosibkr0 --opt com.docker.network.bridge.enable_icc=false olbostrade_contabo_broker_private
docker network create --driver bridge --ipv6=false --subnet 10.250.241.0/24 \
  --opt com.docker.network.bridge.name=olbosibkr1 --opt com.docker.network.bridge.enable_icc=false olbostrade_contabo_ibkr_egress
python3 "$WORK/repo/deploy/contabo/g4_host_netfacts.py" || echo "netfacts exit code $?"
```

Result recorded by the owner: both networks present as expected with zero members, and `g4_host_netfacts` verdict **`BLOCKED`** (see the status above). Stop there.

**Step 4 — prepare the seeded settings volume and the secret file.** The volume name is fixed by the Gateway compose file. Pull the pinned image (its digest is the pin), seed, then verify:

```bash
set -euo pipefail
WORK="<the WORK directory printed by step 1>"
cd "$WORK/repo"
docker pull ghcr.io/gnzsnz/ib-gateway@sha256:5b91c20fcf1f4fd6374ed18e1999ac0947b0824e286425bcc8d01fe4ea6c47bf
python3 deploy/contabo/gateway_settings_seed.py --volume olbostrade_contabo_ibkr_settings
python3 deploy/contabo/gateway_settings_seed.py --volume olbostrade_contabo_ibkr_settings --execute --confirm olbostrade_contabo_ibkr_settings
python3 deploy/contabo/gateway_settings_check.py --volume olbostrade_contabo_ibkr_settings
```

Expected: `dry_run_ok`, then `seeded_verified`, then `RESULT: verified`. The password file is entered by you only and never leaves the host. The creation is exclusive (it fails if the path already exists, as a file or a link), so an existing credential is never overwritten:

```bash
set -euo pipefail
SECRET=/etc/olbos/secrets/ibkr_password
install -d -m 0700 -o root -g root /etc/olbos/secrets
test ! -e "$SECRET"
test ! -L "$SECRET"
( umask 077; set -o noclobber; read -rs -p 'IBKR paper password: ' IBKR_PW; echo; printf '%s' "$IBKR_PW" > "$SECRET" )
chown root:root "$SECRET"
chmod 0400 "$SECRET"
test "$(stat -c '%F %U %G %a %h' "$SECRET")" = "regular file root root 400 1"
ls -l "$SECRET"
```

Expected: one regular file, `-r--------`, owner and group `root`, link count 1. Do not paste the password anywhere, including this conversation.

**Step 5 — create (never start) the holder and the Gateway.** `create` builds the containers and starts nothing; the Gateway's own command is the startup lock in any case:

```bash
set -euo pipefail
WORK="<the WORK directory printed by step 1>"
cd "$WORK/repo"
export PRIVATE_GATEWAY_IP=10.250.240.10 OPS4_PAPER_USER="<paper-username>" OPS4_PASSWORD_FILE=/etc/olbos/secrets/ibkr_password
docker compose -f docker-compose.coolify.ibkr-isolated.yml --profile paper-handover create
docker ps -a --format '{{.Names}}  {{.Status}}' | grep -E '^ibkr-'
```

Expected: exactly two lines, `ibkr-namespace-holder  Created` and `ibkr-gateway  Created`. `OPS4_HANDOVER_APPROVED` is not set (it defaults to `no`).

**Step 6 — verify the created holder before it runs (read-only), and record its identity.** These are the facts that make the window safe:

```bash
set -euo pipefail
HOLDER_ID="$(docker inspect -f '{{.Id}}' ibkr-namespace-holder)"
echo "HOLDER_ID=$HOLDER_ID"
docker inspect -f '{{.Config.User}} | {{json .HostConfig.CapDrop}} | {{json .HostConfig.CapAdd}} | {{.HostConfig.ReadonlyRootfs}} | {{.HostConfig.Privileged}} | {{json .HostConfig.RestartPolicy.Name}} | {{json .Mounts}} | {{json .Config.Entrypoint}} {{json .Config.Cmd}} | {{.Config.Image}}' "$HOLDER_ID"
docker inspect -f '{{json .HostConfig.Dns}} {{json .HostConfig.PortBindings}} {{.HostConfig.NetworkMode}} {{json .HostConfig.SecurityOpt}} {{json .HostConfig.Sysctls}}' "$HOLDER_ID"
docker inspect -f '{{range $name, $net := .NetworkSettings.Networks}}{{$name}} {{$net.NetworkID}}{{"\n"}}{{end}}' "$HOLDER_ID"
docker inspect -f '{{json .Config}}{{json .HostConfig}}' "$HOLDER_ID" | sha256sum
```

Expected, exactly: user `65534:65534`; `CapDrop` `["ALL"]`; `CapAdd` null; read-only root `true`; privileged `false`; restart policy `"no"`; mounts `[]`; entrypoint
`["/bin/sh","-c"]` and cmd `["exec sleep 2147483647"]`; image the pinned digest; DNS `["127.0.0.1"]`; no port bindings (`{}` or `null`); `SecurityOpt` `["no-new-privileges:true"]`;
`Sysctls` exactly `net.ipv6.conf.all.disable_ipv6` and `net.ipv6.conf.default.disable_ipv6`, both `"1"`; and exactly two attachments, `olbostrade_contabo_broker_private` with the broker
network id and `olbostrade_contabo_ibkr_egress` with the egress network id recorded above. (How Docker reports the attachments of a container that has not started is to be confirmed at the
first real run: any difference from this list is a stop, not something to explain away.) Write down `HOLDER_ID` and the final checksum.

**Step 7 — start the holder, and only the holder, by its recorded identity.** Immediately before the start, re-read the identity and the configuration and compare them with step 6; any difference refuses:

```bash
set -euo pipefail
HOLDER_ID="<the HOLDER_ID recorded in step 6, 64 hex characters>"
HOLDER_HASH="<the checksum recorded in step 6, 64 hex characters>"
test "$(docker inspect -f '{{.Id}}' ibkr-namespace-holder)" = "$HOLDER_ID"
test "$(docker inspect -f '{{json .Config}}{{json .HostConfig}}' "$HOLDER_ID" | sha256sum | cut -d' ' -f1)" = "$HOLDER_HASH"
test "$(docker inspect -f '{{.State.Status}}' "$HOLDER_ID")" = created
docker start "$HOLDER_ID"
```

Then wait for health and read the result. Nothing else is started:

```bash
set -euo pipefail
for i in 1 2 3 4 5 6; do s=$(docker inspect -f '{{.State.Running}} {{.State.Health.Status}}' ibkr-namespace-holder); echo "$s"; if [ "$s" = "true healthy" ]; then break; fi; sleep 5; done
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
WORK="<the WORK directory printed by step 1>"
python3 "$WORK/repo/deploy/contabo/g4_host_netfacts.py" || echo "netfacts exit code $?"
python3 "$WORK/repo/deploy/contabo/gateway_startup_gate.py" gate || echo "gate exit code $?"
```

Other checks in the gate may also fail; they are listed in the output and sent to me, not worked around. Expected from `g4_host_netfacts`: both networks present, **one member each** (the holder), nft tables still absent, and the `br_netfilter` facts re-read with the bridges present. Expected from the
gate: the holder checks pass (one idle holder, running and healthy, restart policy `no`, identity readable); the namespace-local policy is **not** readable (nothing is installed yet); the
approved-policy file is absent; the audit still carries its known failures; and the gate still ends `REFUSED`. Send me both outputs.

## What this does not solve (two blockers, not footnotes)

**1. `br_netfilter` (observed `BLOCKED`).** See the status at the top. The compatible design is a separate, focused change (draft PR #377) and needs a real-Docker packet lab with Docker 29, `ICC=false`, `br_netfilter` active and the host guard present: a third peer, spoofed addresses, the wrong port and direction, IPv6, ARP, the host, the egress bridge, an unrelated network, and rule absence after a Docker restart and a reboot. Until that is reviewed and passes, no step after step 3 is run.

**2. The backend sequence is unresolved (an earlier draft of this document proposed a sequence; it is withdrawn).** The firewall tool cannot plan with the holder alone: `firewall_apply.py` takes a live inventory of two endpoints on the broker bridge, the backend and the Gateway (the holder), and
derives each one's host-side veth, MAC, IP and endpoint id from the kernel. A veth exists only while its container runs, and the veth name changes at every start. So the backend must be running and attached before the firewall can be planned, yet the
backend must not start before the production database has been restored (its startup runs migrations), and the private overlay explicitly requires the host rules to be **installed and verified before** `PRIVATE_PATH_APPROVED=yes`. Starting the backend with that flag first would waive
the overlay's own precondition, so it is not proposed. A reviewed sequence, rehearsed on a **disposable** database, is required, and a placeholder container for the backend's role is the alternative to evaluate (it would still need a re-apply when the real backend takes its place).

Also unimplemented: there is no tool for the holder start itself (steps 6 and 7 are manual by design), and the unlocked Gateway command does not exist.

## Rollback of this procedure

Only the holder was started: `docker stop ibkr-namespace-holder`. The created containers, the two networks and the seeded volume are left in place unless you separately decide to remove them
(removal is its own authorised step; the volume and networks hold no data of value yet, but a removal mistake on a shared host is the thing to avoid). Hetzner, the Coolify applications and the
production database were never touched by any step above.
