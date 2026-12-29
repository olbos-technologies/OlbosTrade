#!/usr/bin/env bash
# Daily backup of the production database on Contabo, with an encrypted copy off the server. Root only.
#
#   db_backup.sh setup <database container>   once, attended: storage keys, encryption key, installation, first backup
#   db_backup.sh run                          what the daily job runs
#   db_backup.sh status                       how old the last complete backup is; fails when it is too old
#   db_backup.sh restore-test                 downloads the newest off-server copy, decrypts it and restores it into a throwaway
#                                             database without a network. The production database is only read.
#
# `setup` installs a copy of this file, so the daily job does not change when the repository checkout does. The off-server copy is
# encrypted for a key whose private half is shown once and never stored here: a stolen server or storage account cannot read it, and
# without that key nobody can. A run counts only after the uploaded file was read back and matched. Old off-server copies are left to
# the storage's own expiry rule: this script never deletes there.
set -euo pipefail
umask 077

CONF_DIR="${OLBOS_BACKUP_CONF:-/etc/olbos-backup}"
DIR="${OLBOS_BACKUP_DIR:-/var/backups/olbostrade}"
INSTALLED="${OLBOS_BACKUP_BIN:-/usr/local/sbin/olbos-db-backup}"
CRON="${OLBOS_BACKUP_CRON:-/etc/cron.d/olbos-db-backup}"
KEEP_DAYS=14
MAX_AGE_HOURS=26
DB_USER=olbosquant DB_NAME=olbostrade

stop() { echo "STOPPED: $*" >&2; exit 1; }
ask() { local reply=""; read -r -p "$1" reply </dev/tty || true; printf '%s' "$reply"; }
ask_hidden() { local reply=""; read -r -s -p "$1" reply </dev/tty || true; echo >/dev/tty; printf '%s' "$reply"; }
remote() { rclone --config "$CONF_DIR/rclone.conf" --contimeout 30s --timeout 5m --retries 3 "$@"; }
sum() { sha256sum | cut -d' ' -f1; }

load() {
  [ -r "$CONF_DIR/backup.conf" ] || stop "not set up yet; run: db_backup.sh setup <database container>"
  # shellcheck disable=SC1091
  . "$CONF_DIR/backup.conf"
  [[ -n "${DB_CONTAINER:-}" && -n "${BUCKET:-}" && -n "${RECIPIENT:-}" ]] || stop "the settings are incomplete"
}

run() {
  load
  install -d -m 700 "$DIR"
  exec 9>"$DIR/.lock"; flock -n 9 || stop "another backup is running"
  find "$DIR" -maxdepth 1 -name '.work.*' -type d -mmin +1440 -exec rm -rf -- {} +       # left by a power cut
  WORK="$(mktemp -d "$DIR/.work.XXXXXX")"; trap 'rm -rf -- "$WORK"' EXIT
  local stamp name tables size want got
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"; name="olbostrade-$stamp.dump"
  [ ! -e "$DIR/$name" ] || stop "$name already exists"
  timeout 1800 docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$WORK/dump" || stop "the database could not be read"
  docker exec -i "$DB_CONTAINER" pg_restore --list < "$WORK/dump" > "$WORK/list" || stop "the backup is not readable"
  tables="$(grep -c 'TABLE DATA' "$WORK/list" || true)"
  [ "$tables" -gt 0 ] || stop "the backup holds no tables"
  size="$(stat -c %s "$WORK/dump")"
  mv -- "$WORK/dump" "$DIR/$name"
  echo "saved $DIR/$name ($size bytes, $tables tables)"

  age -r "$RECIPIENT" -o "$WORK/$name.age" "$DIR/$name" || stop "the backup could not be encrypted; the copy on this server is kept"
  want="$(sum < "$WORK/$name.age")"
  remote copyto "$WORK/$name.age" "offsite:$BUCKET/$name.age" || stop "the off-server copy failed; the copy on this server is kept"
  # Assigned first: inside a comparison, a read that failed after sending its bytes would go unnoticed.
  got="$(remote cat "offsite:$BUCKET/$name.age" | sum)" || stop "the off-server copy could not be read back; the copy on this server is kept"
  [ "$got" = "$want" ] || stop "the off-server copy does not match; the copy on this server is kept"
  echo "off-server copy verified: $name.age"

  printf '%s %s %s %s\n' "$(date +%s)" "$name" "$size" "$tables" > "$WORK/ok"
  mv -f -- "$WORK/ok" "$DIR/last-success"
  # Only after a complete run, so a broken job never uses up the good copies.
  find "$DIR" -maxdepth 1 -name 'olbostrade-*.dump' -type f -mtime "+$KEEP_DAYS" -delete
  echo "RESULT: backup_complete"
}

status() {
  load
  local when name size tables hours
  [ -r "$DIR/last-success" ] || stop "no complete backup has been made yet"
  read -r when name size tables < "$DIR/last-success"
  hours=$(( ($(date +%s) - when) / 3600 ))
  echo "last complete backup: $name, $hours hours ago ($size bytes, $tables tables)"
  [ "$hours" -le "$MAX_AGE_HOURS" ] || stop "the last complete backup is too old; read $DIR/log.txt"
  echo "RESULT: backup_recent"
}

restore_test() {
  load
  local name image box key tables trades source_trades
  name="$(remote lsf "offsite:$BUCKET" --include 'olbostrade-*.dump.age' | sort | tail -n 1)" || stop "the off-server storage could not be read"
  [ -n "$name" ] || stop "no off-server copy was found"
  image="$(docker inspect -f '{{.Config.Image}}' "$DB_CONTAINER")"
  install -d -m 700 "$DIR"
  WORK="$(mktemp -d "$DIR/.work.XXXXXX")"; box="olbos-restore-test-$$"
  # shellcheck disable=SC2064
  trap "docker rm -f -v '$box' >/dev/null 2>&1 || true; rm -rf -- '$WORK'" EXIT
  echo "testing the off-server copy $name"
  remote copyto "offsite:$BUCKET/$name" "$WORK/copy.age" || stop "the off-server copy could not be downloaded"
  key="$(ask_hidden 'Backup key (starts with AGE-SECRET-KEY-, stays hidden): ')"
  age -d -i <(printf '%s\n' "$key") -o "$WORK/dump" "$WORK/copy.age" || stop "this key does not open the backup"
  unset key
  docker run -d --rm --name "$box" --network none -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_USER="$DB_USER" -e POSTGRES_DB="$DB_NAME" \
    "$image" >/dev/null || stop "the throwaway database did not start"
  # The image starts a temporary server first and restarts it; only the final one listens on TCP.
  for _ in $(seq 60); do docker exec "$box" pg_isready -q -h 127.0.0.1 -U "$DB_USER" -d "$DB_NAME" && break; sleep 1; done
  docker exec -i "$box" pg_restore -U "$DB_USER" -d "$DB_NAME" --exit-on-error < "$WORK/dump" || stop "the backup did not restore"
  count() { docker exec "$1" psql -U "$DB_USER" -d "$DB_NAME" -Atc "$2"; }
  tables="$(count "$box" "select count(*) from information_schema.tables where table_schema='public'")"
  trades="$(count "$box" 'select count(*) from trades')"; source_trades="$(count "$DB_CONTAINER" 'select count(*) from trades')"
  echo "restored $tables tables and $trades trades (production has $source_trades now)"
  [[ "$tables" -gt 0 && "$trades" -gt 0 ]] || stop "the restored database is empty"
  echo "RESULT: restore_verified"
}

setup() {
  local db="${1:-}" account bucket id secret key recipient
  [ -n "$db" ] || stop "usage: db_backup.sh setup <database container>"
  [ "$(docker inspect -f '{{.State.Status}}' "$db" 2>/dev/null)" = running ] || stop "$db is not running"
  for tool in rclone age age-keygen flock; do command -v "$tool" >/dev/null || stop "$tool is missing; run: apt-get install -y rclone age"; done
  [ ! -e "$CONF_DIR/backup.conf" ] || stop "already set up ($CONF_DIR); move that directory aside first to start over"
  account="$(ask 'Cloudflare account ID (32 characters): ')"
  bucket="$(ask 'Bucket name: ')"
  id="$(ask 'Access Key ID: ')"
  secret="$(ask_hidden 'Secret Access Key (stays hidden): ')"
  [[ "$account" =~ ^[0-9a-f]{32}$ ]] || stop "that is not an account ID"
  [[ "$bucket" =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ ]] || stop "that is not a bucket name"
  [[ "$id" =~ ^[0-9A-Za-z]{16,128}$ && "$secret" =~ ^[0-9A-Za-z]{32,128}$ ]] || stop "those are not storage keys"
  install -d -m 700 "$CONF_DIR"
  printf '[offsite]\ntype = s3\nprovider = Cloudflare\naccess_key_id = %s\nsecret_access_key = %s\nendpoint = https://%s.r2.cloudflarestorage.com\nacl = private\nno_check_bucket = true\n' \
    "$id" "$secret" "$account" > "$CONF_DIR/rclone.conf"
  unset secret
  remote lsf "offsite:$bucket" --max-depth 1 >/dev/null || stop "the storage did not accept these values; correct them and run setup again"

  key="$(age-keygen 2>/dev/null | grep '^AGE-SECRET-KEY-')"
  recipient="$(age-keygen -y <(printf '%s\n' "$key"))"
  { echo; echo "This is the only key that opens the off-server copies. Save it in your password manager NOW. It is not stored here"
    echo "and is never shown again. Do not send it to anyone, and do not paste it into a chat."; echo; echo "$key"; echo; } >/dev/tty
  unset key
  key="$(ask_hidden 'Paste the key back from your password manager (stays hidden): ')"
  [ "$(age-keygen -y <(printf '%s\n' "$key") 2>/dev/null)" = "$recipient" ] || stop "that is not the key above; nothing was installed, run setup again"
  unset key
  printf 'DB_CONTAINER=%q\nBUCKET=%q\nRECIPIENT=%q\n' "$db" "$bucket" "$recipient" > "$CONF_DIR/backup.conf"

  install -d -m 700 "$DIR"
  install -m 0700 "$0" "$INSTALLED"
  printf 'SHELL=/bin/bash\nPATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n10 6 * * * root %s run >> %s/log.txt 2>&1\n' "$INSTALLED" "$DIR" > "$CRON"
  chmod 0644 "$CRON"
  echo "installed; a backup runs every day at 06:10 server time. Making the first one now."
  "$INSTALLED" run || stop "the daily job is installed, but the first backup failed; fix the cause, then run: $INSTALLED run"
}

[ "$(id -u)" = 0 ] || stop "run as root"
case "${1:-}" in
  setup) setup "${2:-}" ;;
  run) run ;;
  status) status ;;
  restore-test) restore_test ;;
  *) stop "usage: db_backup.sh setup <database container> | run | status | restore-test" ;;
esac
