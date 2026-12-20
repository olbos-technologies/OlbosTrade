## Unreleased — Read-only seeded-settings checker for the Gateway volume

- Adds `deploy/contabo/gateway_settings_check.py`, which re-reads the seeded Gateway settings before an authorised start by mounting the volume read-only into one offline throwaway container and passing only when the Peer and Region lines are exactly the reviewed `cdc1` seed under the expected section; it changes nothing, starts nothing and is not an approval.
