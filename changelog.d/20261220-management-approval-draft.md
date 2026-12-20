## Unreleased — Approval-file drafting helper for the G4 exception

- Adds `deploy/contabo/management_approval_draft.py`, which turns the inventory proposal into the exact-identity approval document for the four owner-approved containers and the revalidated `staticroute` cron hash with a 7-day expiry, refuses anything else, never writes the approval path and re-loads its draft through the audit's own loader; it enables and changes nothing.
