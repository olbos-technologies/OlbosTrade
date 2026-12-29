# Daily database backup

`db_backup.sh` copies the production database every day at 06:10 server time. The server keeps 14 days in `/var/backups/olbostrade`. An
encrypted copy goes to a private Cloudflare R2 bucket. A run counts only after the uploaded file was read back and matched.

It reads the database and nothing else: it does not stop, change or restart any container, and trading and the Gateway are not involved.

## Once, in Cloudflare

1. R2 object storage: create a bucket, default location, not public.
2. Bucket settings, object lifecycle rules: delete objects after 30 days. The script never deletes there.
3. R2, API tokens, Manage: create a token with **Object Read & Write**, applied to **this bucket only**. Keep the Access Key ID, the Secret
   Access Key and the account ID (the first part of the endpoint address).

## Once, on the server (root, in a terminal)

    apt-get install -y rclone age
    bash deploy/contabo/db_backup.sh setup <database container>

It asks for those values, shows the backup key **once**, asks for it back, installs the daily job and makes the first backup. The key
belongs in a password manager. It is not stored on the server, and the off-server copies cannot be opened without it.

## Then

    olbos-db-backup status          # RESULT: backup_recent
    olbos-db-backup restore-test    # asks for the key; restores the off-server copy into a throwaway database without a network

Run the restore test after setup and about once a month. Nothing sends a message when a daily run fails: check `status` weekly.

Not covered: the settings and secrets in Coolify, and the files under `/etc/olbos`. Keep the secrets in a password manager. Restoring into
production is a separate decision that needs a broker reconciliation; there is deliberately no command for it.
