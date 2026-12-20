# OPS-4 shared Contabo host acceptance — design candidate

Owner direction: use the existing Contabo VPS, without purchasing another
server or disrupting its existing applications. The previous dedicated-host
proposal remains a conservative alternative, not the current deployment
target. This document does not authorize a deploy, Gateway login, removal of
Coolify components, production database restore or trading.

## Explicit boundary decision

A Docker private network is a boundary against ordinary unrelated
containers and external traffic, not against the host root administrator or
a root-equivalent management service. The existing Coolify management plane
uses Docker socket access and root SSH. Its proxy and sentinel were observed
with host Docker access. The existing G4 audit correctly refuses this
topology. Do not suppress its checks or treat a Docker socket mounted
read-only as a safe privilege restriction.

The owner must explicitly accept the management plane as trusted
infrastructure before a shared-host startup design can be enabled. This
requires account/security review, credential rotation as applicable to the
provider incident, confirmation of legitimate administrators and automation,
and independent review. If the owner requires isolation from Coolify or
host root itself, this topology cannot supply that guarantee.

## Proposed application topology and required checks

- Public HTTPS terminates at the existing reverse proxy. Only the frontend
  needs ingress; protect routes and API with existing application
  authentication. DB stays internal with no host-published service port.
- Backend has its application network and a separately reviewed broker path;
  Gateway is not a Coolify-managed resource and uses an explicitly reviewed
  manually controlled lifecycle with no restart automation. Gateway and
  namespace-holder have no Docker socket, added escape capabilities or
  unrelated peer access. Use the verified dedicated bridge and namespace
  policy candidates, G2/G3 reviewed destinations and exact observed veth
  identity. No broad host firewall changes that affect other apps.
- Inventory all containers (including stopped), mounts, devices,
  capabilities, networks, management SSH and Docker access. Treat
  root-equivalent services as infrastructure principals, not normal peers.
  Investigate every unreadable or unclassified observation. Review exact
  immutable container/image/config identities and access reasons; do not
  approve a name, label or image tag alone. Root/management change or
  redeploy invalidates reviewed identity; re-audit before further startup.
- Verify independently the Coolify permissions, token/key inventory,
  root access, deployment/webhook/cron automation, provider trust, host
  API access, no competing gateway and lack of published broker or DB
  ports. Keep all existing applications untouched during the audit.
- Exercise namespace and host-firewall packet controls in a disposable
  lab, including bridge filtering and restart/drift behavior. After any
  actual host network change require owner-approved re-verification.
  A reviewed inventory does not prevent trusted root from changing rules.
- Before any actual broker connectivity, complete R1, G2/G3/G4, startup
  control and private-path review. Final rehearsal must be against
  disposable storage; leave production DB empty until cutover approval.
  Require account-wide matching read-only snapshots, fresh protective-stop
  attestation, no exposure-increasing/orphan or ambiguous linked orders,
  exclusive gateway handover, rollback readiness and separate broker-write
  activation approval. Never cancel/modify protective orders to pass.

## Offline management inventory candidate

`shared_management_review.review(before, after, expected)` compares two
normalized full peer inventories and a separately reviewed exact set of
management peers. Each observation records the full container ID, name,
resolved image ID (64 lowercase hex without prefix), SHA-256 of the reviewed
effective configuration, and a list of normalized risk labels. The expected
management rows include the role
`trusted_infrastructure_management`. The reviewer must verify that each row
actually belongs to the permitted infrastructure management plane; ordinary
apps must not be marked trusted merely to make a check pass.

This is only an offline consistency candidate. It does not collect Docker
data, classify raw inspect output, authenticate the owner manifest, verify
completeness, or prove a running service is trustworthy. Config digests
must be calculated locally by a future reviewed collector; raw configuration
can contain secrets and must not leave the host. An omitted risk,
fabricated or incomplete capture can undermine the result. Unknown labels,
duplicates, missing entries, changed identities or unreviewed risky peers
refuse; the result always reports startup and cutover authorization false.
Integrate nothing into G4 until independent review, trusted collection and
the explicit owner boundary decision are recorded. The original G4 peer
exclusion remains in force.
