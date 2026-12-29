#!/usr/bin/env bash
# Tells the owner when OlbosTrade on Contabo is down. Root only.
#
#   app_alert.sh setup <backend> <frontend> <dashboard> <database>   once, attended (container names)
#   app_alert.sh run        what the job runs every 5 minutes
#   app_alert.sh status     whether OlbosTrade is up now, and the last changes
#   app_alert.sh test       makes the outside service send one real alert, then clears it
#
# A server that is off cannot report that it is off. So this sends a sign of life to an outside service (healthchecks.io) only while
# everything works, and that service writes to the owner when the signs stop. The signal is a bare request: it carries no name, no
# account, no position and no reason. The reason stays here, in log.txt.
#
# It only reads. It never starts, stops or restarts anything.
set -euo pipefail
umask 077
CONF_DIR="${OLBOS_ALERT_CONF:-/etc/olbos-alert}"
DIR="${OLBOS_ALERT_DIR:-/var/lib/olbos-alert}"
INSTALLED="${OLBOS_ALERT_BIN:-/usr/local/sbin/olbos-app-alert}"
PROXY=coolify-proxy                                           # serves the dashboard address
CRON="${OLBOS_ALERT_CRON:-/etc/cron.d/olbos-app-alert}"

stop() { echo "STOPPED: $*" >&2; exit 1; }
load() {
  [ -r "$CONF_DIR/alert.conf" ] || stop "not set up yet; run: app_alert.sh setup <backend> <frontend> <dashboard> <database>"
  # shellcheck disable=SC1091
  . "$CONF_DIR/alert.conf"
  [[ -n "${BACKEND:-}" && -n "${FRONTEND:-}" && -n "${DASHBOARD:-}" && -n "${DB:-}" && -n "${URL:-}" ]] || stop "the settings are incomplete"
}
# The address goes in on standard input, so it does not show in the process list.
signal() { printf 'url = "%s"\n' "$URL${1:-}" | curl -K - -fsS -m 10 --retry 3 -A olbos-alert -o /dev/null; }
health() { timeout 20 docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$1" 2>/dev/null || true; }

problem() {                                                    # prints the first thing that is wrong, or nothing
  local reply
  [ "$(health "$DB")" = healthy ] || { echo "the database is not running"; return; }      # the app's own health answer does not cover it
  [ "$(health "$BACKEND")" = healthy ] || { echo "the app is not running"; return; }
  reply="$(timeout 30 docker exec "$BACKEND" curl -fsS -m 10 http://127.0.0.1:8000/health 2>/dev/null)" || { echo "the app does not answer"; return; }
  grep -qE '"broker_connected": ?true' <<<"$reply" || { echo "the app is not connected to IBKR"; return; }
  [ "$(health "$FRONTEND")" = running ] || { echo "the web page is not running"; return; }
  [ "$(health "$DASHBOARD")" = healthy ] || { echo "the dashboard is not running"; return; }
  case "$(health "$PROXY")" in healthy|running) ;; *) echo "the web proxy is not running"; return ;; esac
}

run() {
  load
  install -d -m 700 "$DIR"
  exec 9>"$DIR/.lock"; flock -n 9 || exit 0                    # the previous check is still busy
  local now last; now="$(problem)"; now="${now:-up}"
  last="$(cat "$DIR/state" 2>/dev/null || true)"
  if [ "$now" != "$last" ]; then
    echo "$(date '+%F %T %Z')  $now" >> "$DIR/log.txt"
    printf '%s\n' "$now" > "$DIR/state"
  fi
  [ "$now" = up ] || { echo "RESULT: down ($now); no sign of life was sent"; return 1; }
  signal || stop "OlbosTrade is up, but the sign of life could not be sent"
  echo "RESULT: up"
}

status() {
  load
  local now; now="$(problem)"
  echo "last changes:"; tail -n 5 "$DIR/log.txt" 2>/dev/null || echo "  none recorded"
  [ -z "$now" ] || stop "OlbosTrade is down: $now"
  echo "RESULT: up"
}

send_test() {
  load
  signal /fail || stop "the alert service could not be reached"
  echo "An alert was requested; it should reach you within a few minutes. The next check, within 5 minutes, clears it."
  echo "RESULT: test_sent"
}

setup() {
  [ $# = 4 ] || stop "usage: app_alert.sh setup <backend> <frontend> <dashboard> <database>"
  [ ! -e "$CONF_DIR/alert.conf" ] || stop "already set up ($CONF_DIR); move that directory aside first to start over"
  for tool in curl flock timeout; do command -v "$tool" >/dev/null || stop "$tool is missing"; done
  BACKEND="$1" FRONTEND="$2" DASHBOARD="$3" DB="$4" URL=""
  local now; now="$(problem)"; [ -z "$now" ] || stop "OlbosTrade must be up during the setup: $now"
  read -r -p 'Ping URL from healthchecks.io: ' URL </dev/tty || true
  [[ "$URL" =~ ^https://hc-ping\.com/[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || stop "that is not a ping URL (https://hc-ping.com/ and a long id)"
  signal || stop "the alert service did not accept this address; nothing was installed"
  install -d -m 700 "$CONF_DIR" "$DIR"
  printf 'BACKEND=%q\nFRONTEND=%q\nDASHBOARD=%q\nDB=%q\nURL=%q\n' "$BACKEND" "$FRONTEND" "$DASHBOARD" "$DB" "$URL" > "$CONF_DIR/alert.conf"
  install -m 0700 "$0" "$INSTALLED"                            # a copy: the job does not change when the checkout does
  printf 'SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n*/5 * * * * root %s run > /dev/null 2>&1\n' "$INSTALLED" > "$CRON"
  chmod 0644 "$CRON"
  "$INSTALLED" run
  echo "RESULT: alert_installed"
}

[ "$(id -u)" = 0 ] || stop "run as root"
case "${1:-}" in
  setup) shift; setup "$@" ;;
  run) run ;;
  status) status ;;
  test) send_test ;;
  *) stop "usage: app_alert.sh setup <backend> <frontend> <dashboard> <database> | run | status | test" ;;
esac
