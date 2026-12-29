#!/usr/bin/env bash
# Bring OlbosTrade back after a server reboot. Run by the owner, as root, on Contabo, from a terminal.
#
#   after_reboot_start.sh <production app id in Coolify> <dashboard container>
#
# After a reboot everything of OlbosTrade stays off by design and the firewall that lived in the kernel is gone. This script blocks the
# private network first, starts the existing containers behind that block, then hands over to the two reviewed scripts that remove the old
# firewall records and install the firewall and a new Gateway. Every approval word is still typed by the owner. It creates no container,
# changes no version, places no order and cannot turn trading on; if trading was on, it takes that approval away before anything starts.
#
# Running it again after a failure is safe: it starts from the beginning. It never touches a Gateway that is running.
# If only the Gateway stopped, without a reboot, use gateway_restart.sh instead.
set -euo pipefail
umask 077
APP="${1:-}"; DASHBOARD="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(cd "$HERE/../.." && pwd)"
WORK="${OLBOS_REBOOT_WORK:-/root/after-reboot-starts}"
HOLDER=ibkr-namespace-holder; GATEWAY=ibkr-gateway
DB="$APP-db-1"; BACKEND="$APP-backend-1"; FRONTEND="$APP-frontend-1"
APPROVAL=/etc/olbos/management-exception.json
stop() { echo "STOPPED: $*" >&2; exit 1; }
step() { echo; echo "== $*"; }
state() { docker inspect -f '{{.State.Status}}' "$1" 2>/dev/null || true; }
health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$1" 2>/dev/null || true; }
ask() { local reply=""; read -r -p "$1" reply </dev/tty || true; [ "$reply" = "$2" ] || stop "not confirmed"; }
need() { local want="$1" out; shift; out="$("$@" 2>&1)" || true; printf '%s\n' "$out" >> "$LOG"; grep -qE "$want" <<<"$out" || { printf '%s\n' "$out"; stop "expected: $want"; }; OUT="$out"; }
audit() { AUDIT="$(python3 deploy/contabo/gateway_startup_gate.py audit 2>&1)" || true; printf '%s\n' "$AUDIT" >> "$LOG"; grep -q '^AUDIT AUTOMATED CHECKS PASSED' <<<"$AUDIT"; }
start_and_wait() {
  docker start "$1" >/dev/null
  for _ in $(seq 90); do
    case "$(health "$1")" in healthy) echo "$1 is healthy"; return ;; esac
    sleep "${OLBOS_POLL:-2}"
  done
  docker logs --tail 15 "$1" >> "$LOG" 2>&1 || true
  stop "$1 did not become healthy; its last lines are in $LOG"
}

[ "$(id -u)" = 0 ] || stop "run as root"
[ -n "$APP" ] && [ -n "$DASHBOARD" ] || stop "usage: after_reboot_start.sh <production app id in Coolify> <dashboard container>"
for c in "$DB" "$BACKEND" "$FRONTEND" "$HOLDER" "$GATEWAY" "$DASHBOARD"; do [ -n "$(state "$c")" ] || stop "there is no container named $c"; done
case "$(state "$GATEWAY")" in running|restarting|paused) stop "the Gateway is running; nothing was changed" ;; esac
cd "$REPO"

echo "This starts OlbosTrade again after a server reboot and signs in to the IBKR paper account. Trading is off afterwards."
echo "First log out of the IBKR app and website everywhere: another session makes the Gateway stop."
ask "Type RECOVER to continue: " RECOVER
RUN="$WORK/$(date -u +%Y%m%dT%H%M%SZ)"; install -d -m 700 "$WORK" "$RUN"; LOG="$RUN/log.txt"; : > "$LOG"
if [ -e /etc/olbos/trading-approval ]; then mv /etc/olbos/trading-approval "$RUN/"; echo "Trading was on; it is off now."; fi

step "A/D server check"
if ! audit; then
  # Docker re-reads its containers when it starts, which can change their settings fingerprint without any container being replaced.
  # Only that, and the date, may be approved again here. Another container, image, permission or cron file is not offered.
  echo "The server check did not pass. Comparing the approved Coolify containers with the running ones."
  python3 deploy/contabo/management_inventory.py --write "$RUN/proposal.json" >> "$LOG" 2>&1 || { grep FAIL <<<"$AUDIT" || true; stop "the containers could not be compared; see $LOG"; }
  need '^proposal digest=' python3 deploy/contabo/management_approval_draft.py --proposal "$RUN/proposal.json" --show
  DIGEST="$(sed -n 's/^proposal digest=//p' <<<"$OUT")"
  CRON="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["cron_files"][0]["sha256"])' "$APPROVAL")" || stop "the previous approval is unreadable"
  need '^expires ' python3 deploy/contabo/management_approval_draft.py --proposal "$RUN/proposal.json" --expect-proposal-digest "$DIGEST" \
    --expect-cron-sha256 "$CRON" --days 14 --out "$RUN/approval.json"
  EXPIRES="$(sed -n 's/^expires //p' <<<"$OUT")"
  python3 - "$APPROVAL" "$RUN/approval.json" <<'PY' || { grep FAIL <<<"$AUDIT" || true; stop "something other than the settings fingerprint changed; have it reviewed before approving it"; }
import json, sys
old, new = (json.load(open(p)) for p in sys.argv[1:])
fixed = lambda doc: sorted(json.dumps({k: v for k, v in row.items() if k != "config_sha256"}, sort_keys=True) for row in doc["peers"])
if fixed(old) != fixed(new) or old["cron_files"] != new["cron_files"]:
    sys.exit(1)
before = {row["id"]: row["config_sha256"] for row in old["peers"]}
for row in sorted(new["peers"], key=lambda r: r["name"]):
    print(f"  {row['name']}: same container, image and permissions;", "same settings" if before[row["id"]] == row["config_sha256"] else "new settings fingerprint")
PY
  echo "These are the containers you approved before. The new approval lasts until $EXPIRES"
  ask "Type APPROVE to continue: " APPROVE
  cp -p "$APPROVAL" "$RUN/approval.before.json"
  install -m 0600 -o root -g root "$RUN/approval.json" "$APPROVAL.new"
  mv -T "$APPROVAL.new" "$APPROVAL"
  audit || { grep FAIL <<<"$AUDIT" || true; stop "the server check still does not pass"; }
fi
echo "passed"

step "B/D block the private network"
QUARANTINE=(python3 deploy/contabo/quarantine_apply.py)
if ! "${QUARANTINE[@]}" status | grep -q '^RESULT: verified_present'; then
  need '^RESULT: dry_run' "${QUARANTINE[@]}" install
  PLAN="$(sed -nE 's/^plan digest ([0-9a-f]{12}).*/\1/p' <<<"$OUT")"
  need '^RESULT: installed_verified' "${QUARANTINE[@]}" install --execute --confirm "$PLAN"
fi
need '^RESULT: verified_present' "${QUARANTINE[@]}" status
# Left over from an earlier attempt: the network check below needs both networks empty.
for c in "$FRONTEND" "$BACKEND" "$HOLDER"; do case "$(state "$c")" in created|exited|dead) ;; *) docker stop "$c" >/dev/null ;; esac; done
need '^quarantine verified; both pinned networks unchanged and empty' python3 deploy/contabo/holder_precheck.py check
echo "blocked"

step "C/D start the database and the app"
start_and_wait "$DB"
start_and_wait "$BACKEND"
docker start "$FRONTEND" >/dev/null
start_and_wait "$HOLDER"
need '^RESULT: verified_present' "${QUARANTINE[@]}" status

step "D/D firewall and Gateway"
OLBOS_SAME_BACKEND=yes bash "$HERE/backend_replace_begin.sh" "$BACKEND" "$DB"
bash "$HERE/gateway_restart.sh" "$BACKEND" --install-firewall --trading-capable

docker restart "$DASHBOARD" >/dev/null                       # nginx looks the backend up only when it starts
CONNECTED=""
for _ in $(seq 60); do
  if docker exec "$BACKEND" curl -fsS -m 10 http://127.0.0.1:8000/health 2>/dev/null | grep -qE '"broker_connected": ?true' && [ "$(health "$DASHBOARD")" = healthy ]; then CONNECTED=yes; break; fi
  sleep "${OLBOS_POLL:-3}"
done
[ -n "$CONNECTED" ] || stop "the Gateway is signed in, but the app or the dashboard is not connected yet; wait 5 minutes and look at the dashboard"
[ ! -e /etc/olbos/trading-approval ] || stop "trading is unexpectedly on"
echo
echo "The database, app, Gateway and dashboard are running. Trading is off."
echo "RESULT: olbostrade_running"
echo "Now check that every position has its stop before you turn trading on."
