#!/usr/bin/env bash
# Start a NEW Gateway container after the previous one stopped. Run by the owner, as root, on Contabo, from a terminal.
#
# It only runs the reviewed tools in their reviewed order and stops at the first one that does not report success. It asks twice: once
# before it blocks the private network and removes the stopped container and its settings volume, and once before the login. The holder,
# the backend, the installed firewall rules and the database are never touched. It cannot turn trading on.
#
# Running it again after a failure is safe: it starts from the beginning. It never replaces a Gateway that is running.
set -euo pipefail
umask 077
BACKEND="${1:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
WORK="${OLBOS_WORK:-/root/gateway-restarts}"
HOLDER=ibkr-namespace-holder; GATEWAY=ibkr-gateway
VOLUME=olbostrade_contabo_ibkr_settings; SECRET=/etc/olbos/secrets/ibkr_password
HOST_ENTRY=$'8.17.22.31\tcdc1.ibllc.com'
stop() { echo "STOPPED: $*" >&2; exit 1; }
step() { echo; echo "== $*"; }
state() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || true; }
ask() { local reply=""; read -r -p "$1" reply </dev/tty || true; [ "$reply" = "$2" ] || stop "not confirmed"; }
# run a tool, show its output, and require one exact line in it
need() { local want="$1" out; shift; out="$("$@" 2>&1)" || true; printf '%s\n' "$out" >> "$LOG"; grep -qE "$want" <<<"$out" || { printf '%s\n' "$out"; stop "expected: $want"; }; OUT="$out"; }

[ "$(id -u)" = 0 ] || stop "run as root"
[ -n "$BACKEND" ] || stop "usage: gateway_restart.sh <backend container name>"
case "$(state "$GATEWAY")" in
  running|restarting|paused) stop "the Gateway is running; nothing to do" ;;
esac
[ "$(state "$HOLDER")" = running ] && [ "$(state "$BACKEND")" = running ] || stop "the holder and the backend must both be running"
test -f "$SECRET" || stop "the IBKR password file is missing"
cd "$REPO"

echo "This replaces the stopped Gateway and signs in to IBKR again. Trading stays off."
echo "First log out of the IBKR app and website everywhere: another session makes the Gateway stop."
ask "Type RESTART to continue: " RESTART
RUN="$WORK/$(date -u +%Y%m%dT%H%M%SZ)"; install -d -m 700 "$WORK" "$RUN" "$RUN/old"; LOG="$RUN/log.txt"; : > "$LOG"

step "1/6 server check and network block"
need '^AUDIT AUTOMATED CHECKS PASSED' python3 deploy/contabo/gateway_startup_gate.py audit
if ! python3 deploy/contabo/quarantine_apply.py status | grep -q '^RESULT: verified_present'; then
  need '^RESULT: dry_run' python3 deploy/contabo/quarantine_apply.py install
  PLAN="$(sed -nE 's/^plan digest ([0-9a-f]{12}).*/\1/p' <<<"$OUT")"
  need '^RESULT: installed_verified' python3 deploy/contabo/quarantine_apply.py install --execute --confirm "$PLAN"
fi
need '^RESULT: verified_present' python3 deploy/contabo/quarantine_apply.py status

step "2/6 new Gateway container and settings"
IBKR_USER=""
if [ -n "$(state "$GATEWAY")" ]; then
  IBKR_USER="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$GATEWAY" | sed -n 's/^TWS_USERID=//p')"
fi
[ -n "$IBKR_USER" ] || read -r -p 'IBKR paper username (not an email): ' IBKR_USER </dev/tty
[[ "$IBKR_USER" =~ ^[A-Za-z0-9]{6,20}$ ]] || stop "that is not an IBKR username"
[ -z "$(state "$GATEWAY")" ] || docker rm "$GATEWAY" >/dev/null
if docker volume inspect "$VOLUME" >/dev/null 2>&1; then docker volume rm "$VOLUME" >/dev/null; fi
need '^RESULT: seeded_verified' python3 deploy/contabo/gateway_settings_seed.py --volume "$VOLUME" --execute --confirm "$VOLUME"
HOSTS="$(docker inspect -f '{{.HostsPath}}' "$HOLDER")"
grep -qF ibllc.com "$HOSTS" || printf '%s\n' "$HOST_ENTRY" >> "$HOSTS"
[ "$(grep -F ibllc.com "$HOSTS")" = "$HOST_ENTRY" ] || stop "the holder's hosts file has an unexpected IBKR entry"
BEFORE="$(docker inspect -f '{{.Id}} {{.State.Pid}}' "$HOLDER")"
PRIVATE_GATEWAY_IP="$(docker inspect -f '{{(index .NetworkSettings.Networks "olbostrade_contabo_broker_private").IPAddress}}' "$HOLDER")" \
  OPS4_PAPER_USER="$IBKR_USER" OPS4_PASSWORD_FILE="$SECRET" OPS4_HANDOVER_APPROVED=yes OPS4_START_UNLOCKED=yes \
  docker compose -f docker-compose.coolify.ibkr-isolated.yml -f docker-compose.coolify.ibkr-start.yml --profile paper-handover \
  create --no-recreate >> "$LOG" 2>&1 || stop "the Gateway container could not be created; see $LOG"
unset IBKR_USER
[ "$(state "$GATEWAY")" = created ] || stop "the Gateway container is not 'created'"
[ "$(docker inspect -f '{{.Id}} {{.State.Pid}}' "$HOLDER")" = "$BEFORE" ] || stop "the holder changed"
GID="$(docker inspect -f '{{.Id}}' "$GATEWAY")"
IDS=(--holder-id "${BEFORE%% *}" --backend-id "$(docker inspect -f '{{.Id}}' "$BACKEND")" --gateway-id "$GID")

step "3/6 firewall receipt for the new container"
for f in filter-baseline.iptables filter-owned.iptables quarantine-endpoint-binding.json quarantine-release-activation gateway-start-approved gateway-activation; do
  [ ! -e "/etc/olbos/$f" ] || mv "/etc/olbos/$f" "$RUN/old/"
done
RECEIPT=(python3 deploy/contabo/ibkr_compatibility_release_receipt.py "${IDS[@]}")
need '^review draft written' "${RECEIPT[@]}" --rebind-gateway "$RUN/receipt.json" --accept-docker-changes
CHANGES="$(sed -n '/^filter rules changed/,/^review draft/p' <<<"$OUT" | sed '$d')"
need '^live state equals the draft' "${RECEIPT[@]}" --draft "$RUN/receipt.json"
DRAFT="$(sed -nE 's/^draft digest ([0-9a-f]{12}).*/\1/p' <<<"$OUT")"

step "4/6 your approval"
echo "Private network, firewall rules, holder and backend are unchanged. New Gateway: ${GID:0:12}"
echo "$CHANGES"
echo "Rules listed above were added or removed by Docker for other applications. If you do not expect any, stop here."
echo "Typing START approves this firewall receipt, the end of the network block, and one login to the IBKR paper account."
ask "Type START to continue: " START

step "5/6 publish, release, check"
need '^published' "${RECEIPT[@]}" --draft "$RUN/receipt.json" --execute --confirm "$DRAFT"
RELEASE=(python3 deploy/contabo/quarantine_apply.py release "${IDS[@]}")
need '^RESULT: dry_run' "${RELEASE[@]}" --draft-activation "$RUN/release" --minutes 15
STATE="$(sed -nE 's/^verified state ([0-9a-f]{12}):.*/\1/p' <<<"$OUT")"
ln -T "$RUN/release" /etc/olbos/quarantine-release-activation
need '^RESULT: released_verified' "${RELEASE[@]}" --execute --confirm "$STATE"
START=(python3 deploy/contabo/gateway_start.py)
need '^start approval DRAFT written' "${START[@]}" --draft-start-approval "$RUN/start-approval"
ln -T "$RUN/start-approval" /etc/olbos/gateway-start-approved
need '^activation DRAFT written' "${START[@]}" --draft-activation "$RUN/activation" --minutes 15
ln -T "$RUN/activation" /etc/olbos/gateway-activation

step "6/6 start"
need '^started the verified gateway container' "${START[@]}" --execute --confirm "${GID:0:12}"
echo "The Gateway is running. Waiting for the IBKR login (up to 5 minutes)."
for _ in $(seq 20); do
  if docker logs "$GATEWAY" 2>&1 | grep -q 'Login has completed'; then echo "RESULT: gateway_logged_in"; exit 0; fi
  [ "$(state "$GATEWAY")" = running ] || stop "the Gateway stopped during the login; do not retry more than once, IBKR can lock the account"
  sleep "${OLBOS_POLL:-15}"
done
stop "no completed login after 5 minutes; the Gateway is still running. Do not start it again; read its log first"
