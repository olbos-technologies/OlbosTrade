## Unreleased — cutover gate accepts the firewall path this host needs, with proof of release

- The final cutover gate accepted only `firewall_apply.py`'s result, which a `br_netfilter` host cannot produce; it now also accepts the compatibility install's `verified_quarantined`, with the same approved fingerprints.
- On that path it also requires the quarantine release record: `quarantine_apply.py release` now prints it, and the gate refuses a missing, failed, stale or mismatched one.
- The operator sheet's firewall step now describes that order.
