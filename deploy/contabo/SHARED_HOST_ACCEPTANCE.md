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
with host Docker access. The G4 audit correctly refuses this topology by default; the exact-identity
exception on main is shipped disabled. Do not suppress its checks or treat a Docker socket mounted
read-only as a safe privilege restriction.

The owner has explicitly accepted the management plane as trusted
infrastructure (operator sheet v4). This is not peer approval, provider incident
clearance or activation authority. This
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
  identity. The merged apply tool targets exactly three dedicated tables, with
host forward/input/output chains at priority -10 and drops scoped to the two
reviewed dedicated bridges; it must not change Docker or Coolify tables.
Real bridge filtering and packet behavior still need verification.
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

`shared_management_review.review(before, after, expected, expected_names)`
compares two local observations and a separately reviewed owner-named exact
management set. Each capture includes a positive timestamp, independent total
container count and full IDs (including stopped containers), and inspect rows
containing only Id, Name, Image, HostConfig, Config and Mounts. Collect the
count and IDs independently of inspect and at least one second apart. Input
rows must contain the same entire ID set and count. The tool derives risk
labels and configuration digests using the same `management_exception.identity`
and `peer_risk.labels` functions as G4. All raw inspect input stays local;
never save or transmit it in evidence, logs or chat. Expected rows have the
role `trusted_infrastructure_management`; names must match a separately
recorded owner set. Matching a name alone is never enough.

The merged management exception and inventory collector on main are the
operational preparation tools; this comparator is offline only. The collector
does not yet export this full raw-input capture format, and this comparator
must not be represented as runtime proof. Time, count and ID checks cannot
authenticate a dishonest collector. No real host review, approval file,
firewall installation or Gateway activation is performed here.
`startup_authorized` and `cutover_authorized` are always false; the G4
management exception stays disabled pending separate review and approval.


### Separate ordinary-app bind role (candidate, disabled)

The owner observed `mcfinancial-app-1` mounting only
`/root/mcfinancial/club` at `/app/club`, read-only, rprivate, with a
root-owned directory and no reported nested mounts. This is **not**
management trust. The only permitted management names are the three
explicit Coolify services (coolify, coolify-proxy, coolify-sentinel);
a name alone is not approval.

The new role `reviewed_readonly_app_bind` is eligible only for that exact
ordinary-app name, that single exact bind, no extra capabilities, devices,
shared/host namespaces, additional binds or unconfined settings; the
identity and configuration digest still must match an independently reviewed
row. At audit time a bounded metadata-only, no-follow traversal requires
root-owned non-group/other-writable ancestors and tree, no symlinks,
hard-linked files, special files or nested mounts. Unexpected/unreadable
state refuses. The collector distinguishes the role; an offline comparison
cannot verify a host tree. The real audit calls the checker only when the
management exception is enabled; the shipped flag stays disabled.

This candidate neither proves the live directory meets all requirements
nor authorizes a change to McFinancial. Do not alter its deployment or
permissions merely to pass. The approved identities and static-route cron
entry must still be reviewed; root/Coolify remain trusted and can modify
the host later. No Gateway start, production database restore, or broker
activity is authorized.
