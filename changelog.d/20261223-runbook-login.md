## Unreleased — the cutover runbook can sign in

- With dashboard login on, the operator key alone gets HTTP 401, so the runbook's freeze and read steps could not run. It now has sign-in, sign-out and authoritative-read scripts; the freeze and snapshot send the session, and the backend cannot be stopped while one is live.
