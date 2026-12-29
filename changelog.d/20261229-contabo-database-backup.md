## Unreleased — daily database backups on Contabo, with a copy off the server

- `deploy/contabo/db_backup.sh` backs up the production database every day, encrypts it and copies it to a private Cloudflare R2 bucket. Each copy is read back and compared before the run counts. `restore-test` proves that a copy can really be restored. Nothing runs until it is set up; see `deploy/contabo/DATABASE_BACKUP.md`.
- Replacing the backend no longer stops at the last step when an earlier replacement left records under the same name.
