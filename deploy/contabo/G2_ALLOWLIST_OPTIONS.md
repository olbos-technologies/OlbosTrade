# G2/G3 — destination allowlist: what the offline capture showed and the options (decision document; nothing is changed)

Status: **needs an owner decision** for the remaining names and live login (option A now has offline evidence: see "Result of the seeded experiment"). This document changes no rule, no record and no workflow. The reviewed record
`ibkr-destinations.primary.json` (`cdc1.ibllc.com` → `8.17.22.31`, TCP 4000/4001) is unchanged and remains the only approved destination.

## What was observed

The offline vendor capture (workflow `ibkr-offline-dns-capture.yml`, run 50589016822, `main`, attempt 1, dummy credentials, `--network=none`,
150 s, DNS sink answering NXDOMAIN) recorded 38 queries (A and AAAA, UDP only) for these names:

| Name | Class | Covered by the primary-only record? |
|---|---|---|
| `ndc1.ibllc.com` | IBKR primary gateway host (the `ndc1` region) | **No** |
| `ndc1-hb1.ibllc.com`, `ndc1-hb2.ibllc.com` | heartbeat / backup hosts of `ndc1` | No (D3: backups disabled) |
| `gw1-hb99.ibll.com` | unknown; a different domain (`ibll.com`, not `ibllc.com`) | **No**, and not in the renderers' hostname allowlist |
| `api.ibkr.com` | HTTPS name (443) | No: 443 and CDN-style names are outside the design |
| `download2.interactivebrokers.com` | HTTPS name; probably a software version or update check (unverified) | No |
| the container's own hostname | local | n/a |

`cdc1.ibllc.com` was **not** asked for. Hetzner connects to `cdc1` (owner evidence: `Peer=cdc1.ibllc.com:4001`, `Region=usr`, three
established connections to `8.17.22.31`). In that historical run, the difference was expected to come from state: the offline container starts from an image with
no saved `jts.ini`, whereas Hetzner's settings volume remembers the server this account was assigned. That explanation is a **hypothesis**:
nothing in this capture proves it. It also did not reach a login, so it says nothing about what is asked after authentication.

Why it matters: with the primary-only record the namespace resolver has one static host entry (`cdc1`) and drops all other DNS and all other
traffic. On a **new** Contabo settings volume (the runbook requires a new volume with the new image) the Gateway may start by looking up
`ndc1…`, fail, and never log in; or its extra HTTPS lookups may be fatal or merely noisy. We do not know which.

## Options

**A. Keep primary-only; seed the remembered server (preferred first step, no widening).**
Seed the new settings volume with the two non-secret lines Hetzner already uses (`Peer=cdc1.ibllc.com:4001`, `Region=usr`) so the Gateway
goes straight to `cdc1`. Everything else stays dropped. *Risks:* the image may rewrite `jts.ini` at start (its start script applies
settings from environment); the HTTPS lookups may still be needed. *Offline experiment completed:* see the paired results below. Neither run authenticated or established that option A is sufficient for login.

**B. Primary-only plus the bootstrap name (deferred).** Consider adding `ndc1.ibllc.com` (TCP 4000/4001 only) only with evidence of necessity, separate owner approval, and address verification the same way as
`cdc1` (the Hetzner Gateway's own resolution plus at least two public resolvers, recorded as owner evidence). Heartbeat/backup hosts stay
disabled (D3). *Risks:* widens egress to a second address; if IBKR changes it, a new review is needed; `ndc1` may redirect to further hosts.

**C. Add the HTTPS names (`api.ibkr.com`, `download2.interactivebrokers.com`).** Not recommended as a static allowlist: they are
HTTPS (443) and likely CDN-backed, so a stable IP set cannot be reviewed once and trusted. If the Gateway needs them, prefer to find the
setting that disables the update/version check (vendor documentation; unverified) rather than allow the name. Any decision to allow
443 needs its own address verification, and widens the attack surface the isolation design exists to keep small.

**D. A controlled DNS forwarder in the namespace.** Out of scope for this design (it reintroduces DNS as an egress channel). Listed only
so it is not proposed accidentally.

## Result of the seeded experiment (2026-12-20, read from the job logs)

Two captures on the same pinned image, `--network=none`, 150 s, 40 UDP queries each, 0 malformed, A and AAAA only (workflow runs 50675553199 at
`4fe9192b`, no seed; 50676281737 at `f1cd7a00`, seeded `Peer=cdc1.ibllc.com:4001`, `Region=usr` under `[Communication]`; the readback after the run was
exactly those two lines). Both succeeded on attempt 1, with offline controls passing. Job logs and artifact metadata were independently checked in #345; raw ZIP bytes were not separately hash-verified here.

| Input | Run / capture job | Commit | Artifact ID |
|---|---|---|---|
| No seed | [50675553199](https://github.com/olbos-technologies/OlbosTrade/actions/runs/50675553199) / 156369167448 | `4fe9192b6c49daf6188437dac227c63e8678996a` | 17386132303 |
| Seeded Communication | [50676281737](https://github.com/olbos-technologies/OlbosTrade/actions/runs/50676281737) / 156371484563 | `f1cd7a004b93d6be88a5285cc8918b511af5a944` | 17386583194 |

Observed names:

| | no seed | seeded |
|---|---|---|
| server names | `ndc1.ibllc.com`, `ndc1-hb1.ibllc.com`, `ndc1-hb2.ibllc.com` | `cdc1.ibllc.com`, `cdc1-hb1.ibllc.com`, `cdc1-hb2.ibllc.com` |
| other names (both runs) | `api.ibkr.com`, `download2.interactivebrokers.com`, `gw1-hb99.ibll.com`, the container hostname | the same |

Reading: the seeded file makes the vendor go to the reviewed primary host instead of `ndc1`, so the hypothesis holds **for server selection**. It
does not show that the Gateway can log in, or stay connected, with the heartbeat hosts and the four other names unresolved; only a real paper
Gateway test at the rehearsal (owner's 2FA, nothing else changed) answers that. No allowlist is widened by this result, and no name beyond
`cdc1.ibllc.com` is approved.

How to apply option A on the real volume: `gateway_settings_seed.py` creates a NEW volume and writes only those two lines (offline, pinned image,
no secret, nothing started):

```
python3 deploy/contabo/gateway_settings_seed.py --volume <new volume name>                       # dry run: checks only
python3 deploy/contabo/gateway_settings_seed.py --volume <new volume name> --execute --confirm <new volume name>
```

It refuses an existing volume, reads the two lines back and fails unless they are exactly the seeded ones. Confirm the section against the
Hetzner file first with the read-only `awk` in `G3_DNS_CAPTURE.md` (`--section` takes `Communication`, `Logon` or `IBGateway`). The owner's sanitized Hetzner read confirms `[Communication]`.
Do not copy the Hetzner settings/credential volume. Run only after separate owner approval, before creation of the Gateway that mounts this new external volume.
Require `seeded_verified` and record the exact volume and pinned image. The vendor may rewrite settings: reviewed read-only verification before each authorized
start remains required. The seed tool does **not** verify existing volumes; do not re-run it against one. A missing or changed readback stops the start.

## Recommendation

1. A's offline experiment is complete. Keep the primary-only record; the owner must separately approve seed-volume preparation and live rehearsal.
2. At the final rehearsal, after startup and private-network checks pass, use the owner's paper credentials and 2FA, `READ_ONLY_API`, broker writes off,
   execution off and drop-rule counters. Follow the reviewed single-session handover and record blocked connections and login result.
   No order is placed, and no step cancels or changes a protective stop.
3. If A fails, stop. Investigate the cause; B/C require evidence of necessity, fresh address verification, separate review and owner approval.
   Do not widen egress as a workaround.

## Decisions needed from the owner

- Is seed-volume preparation and the primary-only paper rehearsal approved? The completed offline experiment is not login approval.
- If A is insufficient, is `ndc1.ibllc.com` acceptable under B once its address is verified? Heartbeat/backup hosts stay off unless you say otherwise.
- Do you want the HTTPS names investigated for a way to disable the check, or allowed (not recommended)?

## What this document does not do

It does not establish login sufficiency, widen any allowlist, change the renderers, run anything, or establish what the Gateway needs after login.
The original capture 50589016822 lacked populated provenance fields. The later paired runs above were independently checked against their job logs.
Their result supports the regional-selection hypothesis only.
