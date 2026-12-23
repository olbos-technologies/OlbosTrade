## Unreleased — cutover gate accepts the firewall path this host needs

- The final cutover gate accepted only `firewall_apply.py`'s result, which a `br_netfilter` host cannot produce; it now also accepts the compatibility install's `verified_quarantined`, with the same approved fingerprints.
- The operator sheet's firewall step now describes that order.
