# Contabo offline production candidate gate

This candidate reconciles the isolated application rehearsal and the merged commissioning evidence. It is not an activation artifact and does not authorize a production deployment or brokerage session.

## Database image

Both isolated PostgreSQL rehearsal containers ran PostgreSQL 16.16 (linux/amd64) using repository digest `sha256:32d89e53fae4fdd5b1dfc4d5b3bab30ddc63bc11828467ac89f80e4fcb9ae585`, verified from the Contabo host. Pin that exact tested image in the offline production Compose and derived disposable rehearsal. The currently running reserved DB has a different image ID beginning `74da1b01945a` and no recorded repository digest. Do not recreate or alter it during candidate preparation.

Read-only inspection on December 17, 2026 confirmed the reserved DB was healthy, the only container of its Coolify resource, attached only to the internal isolated network (one member), with no published port, expected external volume, and zero public tables.

## Release boundary

- Keep Hetzner unchanged and authoritative. No DNS or gateway handover.
- Leave the reserved Contabo database empty; no commissioning profile, Alembic or restore on this volume before cutover authorization. Keep trading disabled and broker credentials absent.
- CI for the reconciled head and independent review are necessary. The prior runtime evidence is for the application code and the exact DB image from the isolated rehearsal; CI and offline evidence cannot establish live account reconciliation.
- Before any production redeploy, explicitly approve replacing the old DB container with the tested digest, verify the resolved Compose, and recheck the empty database, image identity, network, mounts and health. Do not start the commission profile solely to validate this candidate.
- Before handover, verify a fresh backup and restore, gateway egress and startup controls, current positions and stops, rollback plan, and account/session exclusivity. Stop for any discrepancy. Separate activation approval required; retain Hetzner for at least seven days.
- The WebSocket route fails closed until a genuine broker-backed stream exists; it must never present generated prices as live quotes.

- The dashboard stream indicator stays disabled and does not describe or control gateway session state. Pause and resume requests return 503; the frontend opens no market-data WebSocket until separately reviewed broker-backed streaming is implemented.
