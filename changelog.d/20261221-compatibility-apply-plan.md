## Unreleased — Offline compatibility apply plan

- Adds an immutable, disabled compatibility plan binding existing policy renderers, reviewed endpoints, dedicated network evidence, holder namespace identity, full filter baseline and exact owned chain/hook; refuses drift before an eventual apply or rollback. No live filter mutations, receipt authoring or activation.

- Adds disposable namespace canonicalization of the exact scoped chain; validates the returned matches, binds the canonical chain to the plan digest and compares with an independent scratch chain in the isolated Docker CI lab.
