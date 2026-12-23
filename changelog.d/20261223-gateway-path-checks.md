## Unreleased — Stricter checks before a Gateway or holder start

- The Gateway startup gate now also refuses on a changed firewall chain, an incomplete or stale endpoint receipt, unreviewed networks, unexpected members, or a backend that is not read-only. The holder start procedure requires your two existing networks and a new read-only pre-check before each create or start. Nothing is deployed, and no start is enabled.
