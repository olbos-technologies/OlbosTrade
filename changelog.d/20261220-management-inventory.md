## Unreleased — Read-only management-peer inventory for the G4 exception

- Adds `deploy/contabo/management_inventory.py`, a read-only, root-only, twice-read collector that lists the containers able to reach the host with the audit's own risk labels and exact identity rows, refuses the gateway and unrepresentable peers, and can save a proposal (never an approval) for the owner's review; the exception itself stays disabled and nothing is changed on any host.
