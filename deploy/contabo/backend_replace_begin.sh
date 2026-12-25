#!/usr/bin/env bash
# First half of replacing the production backend container on Contabo. Run by the owner, as root, from a terminal.
#
# The installed firewall is tied to the running backend container, so a new backend needs the firewall removed first and installed again
# afterwards. This script stops the Gateway, blocks the private network, saves the database, removes the firewall and stops there.
# Then the owner redeploys the production app once in Coolify and runs gateway_restart.sh with --install-firewall.
#
# It never touches the backend, the holder, the database contents or any order, and it cannot turn trading on. Positions and protective
# orders stay at the broker; only the watching pauses. Running it again after a failure is safe.
set -euo pipefail
umask 077
BACKEND="${1:-}"; DB="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
WORK="${OLBOS_WORK:-/root/backend-replacements}"
HOLDER=ibkr-namespace-holder; GATEWAY=ibkr-gateway
stop() { echo "STOPPED: $*" >&2; exit 1; }
step() { echo; echo "== $*"; }
state() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || true; }
ask() { local reply=""; read -r -p "$1" reply </dev/tty || true; [ "$reply" = "$2" ] || stop "not confirmed"; }
need() { local want="$1" out; shift; out="$("$@" 2>&1)" || true; printf '%s\n' "$out" >> "$LOG"; grep -qE "$want" <<<"$out" || { printf '%s\n' "$out"; stop "expected: $want"; }; OUT="$out"; }

[ "$(id -u)" = 0 ] || stop "run as root"
[ -n "$BACKEND" ] && [ -n "$DB" ] || stop "usage: backend_replace_begin.sh <backend container name> <database container name>"
for c in "$HOLDER" "$BACKEND" "$DB"; do [ "$(state "$c")" = running ] || stop "$c must be running"; done
[ "$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$BACKEND" | grep -cE '^(EXECUTION_ENABLED|BROKER_WRITES_ENABLED)=false$')" = 2 ] \
  || stop "this backend is not watch-only; turn trading off first"
cd "$REPO"

echo "This stops the Gateway and removes the firewall that belongs to the current backend, behind a full network block."
echo "OlbosTrade stops watching until the new backend and the Gateway are running. Stops and take-profits stay at IBKR."
ask "Type REPLACE to continue: " REPLACE
RUN="$WORK/$(date -u +%Y%m%dT%H%M%SZ)"; install -d -m 700 "$WORK" "$RUN" "$RUN/old"; LOG="$RUN/log.txt"; : > "$LOG"

step "1/4 server check"
need '^AUDIT AUTOMATED CHECKS PASSED' python3 deploy/contabo/gateway_startup_gate.py audit

step "2/4 database backup"
docker exec "$DB" pg_dump -U olbosquant -d olbostrade -Fc > "$RUN/olbostrade.dump" 2>>"$LOG" || stop "the backup failed; nothing was changed"
docker exec -i "$DB" pg_restore --list < "$RUN/olbostrade.dump" > "$RUN/contents.txt" 2>>"$LOG" || stop "the backup is not readable; nothing was changed"
[ "$(grep -c 'TABLE DATA' "$RUN/contents.txt")" -gt 0 ] || stop "the backup holds no tables; nothing was changed"
echo "saved $RUN/olbostrade.dump ($(stat -c %s "$RUN/olbostrade.dump") bytes, $(grep -c 'TABLE DATA' "$RUN/contents.txt") tables)"

step "3/4 stop the Gateway and block the private network"
case "$(state "$GATEWAY")" in ""|created|exited|dead) ;; *) docker stop "$GATEWAY" >/dev/null ;; esac
if ! python3 deploy/contabo/quarantine_apply.py status | grep -q '^RESULT: verified_present'; then
  need '^RESULT: dry_run' python3 deploy/contabo/quarantine_apply.py install
  PLAN="$(sed -nE 's/^plan digest ([0-9a-f]{12}).*/\1/p' <<<"$OUT")"
  need '^RESULT: installed_verified' python3 deploy/contabo/quarantine_apply.py install --execute --confirm "$PLAN"
fi
need '^RESULT: verified_present' python3 deploy/contabo/quarantine_apply.py status

step "4/4 remove the old backend's firewall"
if [ -e /var/lib/olbos/compatibility-journal.bundle.json ]; then
  need '^DRY RUN' python3 deploy/contabo/ibkr_compatibility_retire.py
  DIGEST="$(sed -nE 's/^state digest ([0-9a-f]{12}).*/\1/p' <<<"$OUT")"
  need '^retired_quarantined' python3 deploy/contabo/ibkr_compatibility_retire.py --execute --confirm "$DIGEST"
fi
for f in filter-baseline.iptables filter-owned.iptables quarantine-endpoint-binding.json quarantine-release-activation gateway-start-approved gateway-activation gateway-policy.fingerprint compatibility-activation; do
  [ ! -e "/etc/olbos/$f" ] || mv "/etc/olbos/$f" "$RUN/old/"
done
docker inspect -f '{{.Id}}' "$BACKEND" > "$RUN/old-backend-id"
echo "RESULT: ready_for_redeploy"
echo "Now redeploy the production app ONCE in Coolify. When its backend is healthy, run:"
echo "  bash $HERE/gateway_restart.sh $BACKEND --install-firewall"
