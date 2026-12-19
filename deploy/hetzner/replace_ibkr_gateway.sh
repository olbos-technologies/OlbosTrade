#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════════
# OlbosTrade — replace the running IB Gateway container with a newer image.
#
# WHY THIS EXISTS. On 2026-12-18 IBKR retired Gateway 10.45.1g. The container
# stayed "Up" but its login window showed "The version of the application you are
# running ... is no longer supported" and waited for someone to click OK. Nothing
# in the container log says so — only the screen does — so a restart could never
# help, and the watchdog's circuit breaker opened after four of them. The fix was
# a newer image. The production gateway is a hand-started `docker run`, not a
# compose service, so the knowledge of how to recreate it lived only in shell
# history. This script is that knowledge.
#
# TWO TRAPS IT ENCODES (both were hit on the day)
#   1. A fresh settings volume is required. The image keeps the installed Gateway
#      inside /home/ibgateway/Jts. Mounting the OLD volume over it hides the new
#      install: "Offline TWS/Gateway version 10.50.1l is not installed: can't
#      find jars folder". A new, empty named volume is filled from the image.
#   2. IB_GATEWAY_VERSION and TWS_MAJOR_VRSN are image defaults that `docker
#      inspect` also shows. Copying them to the new container would pin the OLD
#      version. Only an allowlist of operator settings is carried over.
#
# SAFETY
#   * Dry run by default. Nothing is stopped, renamed or started without --apply.
#   * Credentials are copied container -> 0600 temp file -> container and are never
#     printed. The temp file is shredded on exit, including on failure.
#   * The old container is renamed, not removed, and the old volume is untouched,
#     so rolling back is two commands (printed at the end).
#   * The image must be pinned by sha256 digest; a moving tag is refused.
#   * Paper account only: TRADING_MODE must already be "paper" on the old container.
#
# USAGE (on the Hetzner host)
#   bash deploy/hetzner/replace_ibkr_gateway.sh \
#        --image ghcr.io/gnzsnz/ib-gateway@sha256:<64 hex> --volume ibkr-gateway_ibkr_settings_<tag>
#   ...review the plan, then add --apply.   Do this outside market hours.
# ═══════════════════════════════════════════════════════════════════════════════
set -euo pipefail
export PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

NAME="${GATEWAY_NAME:-ibkr-gateway}"
NETWORK="${GATEWAY_NETWORK:-docker_default}"
PUBLISH="${GATEWAY_PUBLISH:-127.0.0.1:4002:4004}"
JTS="/home/ibgateway/Jts"
BACKUP_ROOT="${BACKUP_ROOT:-/root}"
ENV_DIR="${ENV_DIR:-/root}"
STAMP="${STAMP:-$(date -u +%Y%m%d)}"
MANUAL_MARKER="${OLBOS_GATEWAY_MANUAL_START_MARKER:-/etc/olbos/gateway-manual-start}"
# Operator settings carried over. Deliberately excludes IB_GATEWAY_VERSION,
# TWS_MAJOR_VRSN, TWS_PATH, IBC_PATH, SCRIPT_PATH, *_INI*, HOME and PATH (image-owned).
ALLOW='^(TWS_USERID|TWS_PASSWORD|TRADING_MODE|GATEWAY_OR_TWS|READ_ONLY_API|TWOFA_TIMEOUT_ACTION|EXISTING_SESSION_DETECTED_ACTION)='

IMAGE=""; VOLUME=""; APPLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --image)  IMAGE="${2:-}"; shift 2 ;;
    --volume) VOLUME="${2:-}"; shift 2 ;;
    --apply)  APPLY=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

die() { echo "refused: $*" >&2; exit 1; }

[ ! -e "$MANUAL_MARKER" ] \
  || die "$MANUAL_MARKER exists: this is a manual-start host and this script creates a container with --restart unless-stopped"

[[ "$IMAGE" =~ ^ghcr\.io/gnzsnz/ib-gateway@sha256:[0-9a-f]{64}$ ]] \
  || die "--image must be ghcr.io/gnzsnz/ib-gateway@sha256:<64 hex digest>; a tag can move"
[[ "$VOLUME" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "--volume must be a plain volume name"

docker inspect "$NAME" >/dev/null 2>&1 || die "container $NAME not found"

CURRENT_VOLUME="$(docker inspect "$NAME" --format '{{range .Mounts}}{{if eq .Destination "/home/ibgateway/Jts"}}{{.Name}}{{end}}{{end}}')"
[ -n "$CURRENT_VOLUME" ] || die "could not find the settings volume mounted at $JTS"
[ "$VOLUME" != "$CURRENT_VOLUME" ] \
  || die "--volume is the volume already in use ($CURRENT_VOLUME); the new install would stay hidden. Use a new name"

ENV_DIR_OK=0; [ -d "$ENV_DIR" ] && [ -w "$ENV_DIR" ] && ENV_DIR_OK=1
[ "$ENV_DIR_OK" = 1 ] || die "ENV_DIR $ENV_DIR is not a writable directory"

umask 077
ENVFILE="$(mktemp "$ENV_DIR/gw-env.XXXXXX")"
cleanup() { shred -u "$ENVFILE" 2>/dev/null || rm -f "$ENVFILE"; }
trap cleanup EXIT

docker inspect "$NAME" --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E "$ALLOW" > "$ENVFILE" || true
for required in TWS_USERID TWS_PASSWORD; do
  grep -q "^${required}=." "$ENVFILE" || die "$required is missing or empty on $NAME"
done
grep -q '^TRADING_MODE=paper$' "$ENVFILE" || die "TRADING_MODE is not paper on $NAME; this script is paper-only"
echo "settings carried over (names only): $(cut -d= -f1 "$ENVFILE" | sort | tr '\n' ' ')"

PREV="$NAME-prev-$STAMP"
BACKUP="$BACKUP_ROOT/jts-backup-$STAMP"
cat <<EOF_PLAN

PLAN
  1. pull    $IMAGE
  2. backup  $NAME:$JTS  ->  $BACKUP
  3. stop    $NAME, rename it to $PREV   (old volume $CURRENT_VOLUME is left as is)
  4. run     $NAME from the new image on network $NETWORK, publish $PUBLISH,
             settings volume $VOLUME (new, filled from the image), restart unless-stopped
  5. shred the temporary settings file
ROLLBACK
  docker rm -f $NAME && docker rename $PREV $NAME && docker start $NAME
  (this restores the previous state, not service, if IBKR has retired that version)
EOF_PLAN

if [ "$APPLY" != 1 ]; then
  echo
  echo "DRY RUN — nothing was changed. Re-run with --apply to perform the steps above."
  exit 0
fi

docker pull "$IMAGE" >/dev/null
docker cp "$NAME:$JTS" "$BACKUP"
chmod -R go-rwx "$BACKUP"
docker stop "$NAME" >/dev/null
docker rename "$NAME" "$PREV"
docker run -d --name "$NAME" --restart unless-stopped --network "$NETWORK" \
  -p "$PUBLISH" -v "$VOLUME:$JTS" --env-file "$ENVFILE" "$IMAGE" >/dev/null

cat <<'NEXT'

Started. Wait about 3 minutes, then check (the first login can take a moment):
  docker exec ibkr-gateway sh -c "grep -i ':0FA2 .* 0A ' /proc/net/tcp /proc/net/tcp6" | wc -l   # 1+ = API port open
  docker logs ibkr-gateway 2>&1 | grep -i 'login has completed'
  docker exec olbostrade-backend python3 -c 'import json,urllib.request; print(json.load(urllib.request.urlopen("http://127.0.0.1:8000/health",timeout=8)).get("broker_connected"))'
The backend can take a minute or two to reconnect; do not roll back on the first read.
NEXT
