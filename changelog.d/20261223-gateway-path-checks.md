## Unreleased — Stricter checks before a Gateway or holder start

- The Gateway startup gate now also refuses on a changed firewall chain, unexpected or missing network members, restarted endpoints, or endpoints attached without verified guards. The holder start procedure now requires a verified quarantine first. Nothing is deployed, and no start is enabled.
