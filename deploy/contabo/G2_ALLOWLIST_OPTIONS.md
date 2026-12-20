# G2/G3 — destination allowlist and seeded Gateway rehearsal (decision document; nothing is changed)

Status: **offline regional selection observed; live login unproven.** The reviewed record
`ibkr-destinations.primary.json` (`cdc1.ibllc.com` → `8.17.22.31`, TCP 4000/4001) remains the only reviewed destination.
No additional name, address or port is authorized, and no server operation is approved by this document.

## Evidence from the paired offline experiment

Both protected workflow runs completed successfully on attempt 1, with the same pinned vendor image,
offline controls passing, a 150-second capture, 40 UDP A/AAAA queries and zero malformed queries each.
The job logs and artifact metadata were checked independently in PR #345; raw ZIP bytes were not separately hash-verified here.

| Input | Run / capture job | Source commit | Artifact ID |
|---|---|---|---|
| No seed | [50675553199](https://github.com/olbos-technologies/OlbosTrade/actions/runs/50675553199) / 156369167448 | `4fe9192b6c49daf6188437dac227c63e8678996a` | 17386132303 |
| Seeded Communication section | [50676281737](https://github.com/olbos-technologies/OlbosTrade/actions/runs/50676281737) / 156371484563 | `f1cd7a004b93d6be88a5285cc8918b511af5a944` | 17386583194 |

| Observed name | No seed | Seeded | Primary-only record |
|---|---|---|---|
| `ndc1.ibllc.com`, `ndc1-hb1.ibllc.com`, `ndc1-hb2.ibllc.com` | Yes | No | Denied |
| `cdc1.ibllc.com` | No | Yes | Reviewed TCP 4000/4001 only |
| `cdc1-hb1.ibllc.com`, `cdc1-hb2.ibllc.com` | No | Yes | Denied |
| `api.ibkr.com`, `download2.interactivebrokers.com` | Yes | Yes | Denied |
| `gw1-hb99.ibll.com` | Yes | Yes | Denied; different domain from ibllc.com |
| Local container hostname | Yes | Yes | No remote destination |

The seeded run's post-run settings readback was exactly `Peer=cdc1.ibllc.com:4001` and `Region=usr`.
Hetzner owner evidence matches those settings under `[Communication]`; the earlier socket inspection showed Java
connections to `8.17.22.31` on TCP 4000 and 4001, and the owner reported matching resolution from Hetzner, 1.1.1.1
and 8.8.8.8. Address evidence must be refreshed before use, not treated as permanent.

The earlier unseeded experiment (run 50589016822) is historical only. The paired experiment supports option A for regional
selection, not login, authentication, post-login traffic, session continuity or availability.

## Options

**A. Keep primary-only; seed the remembered server (preferred next rehearsal, no widening).**
The offline experiment shows that the seed selects the intended primary name. Before any approved live start, a separate
reviewed settings-volume preparation step must establish the new settings volume, seed only the non-secret
`[Communication]` entries `Peer=cdc1.ibllc.com:4001` and `Region=usr`, and prove the exact readback without copying the
Hetzner credential/configuration volume. The preparation must not run vendor code or permit writes to the broker, must
refuse unexpected existing settings rather than overwrite them, and must be tied to the reviewed vendor image and volume.
Do not assume restart or recreation preserves the seed: verify before each authorized start. This is a preparation
requirement, not an executable or approved host step.

**B. Primary-only plus bootstrap name.** Keep deferred; the observed regional selection no longer justifies adding
`ndc1.ibllc.com`. Any future addition needs evidence of necessity, address verification and separate review/approval.

**C. HTTPS names.** Keep denied. The offline lookup does not prove these are necessary or establish a safe stable IP set.
If the paper rehearsal fails because of them, investigate vendor-supported settings and separately review any proposed
egress change. No speculative mapping or port 443 permission.

**D. Controlled DNS forwarder.** Out of scope; keep denied. Heartbeat/backup hosts also remain denied.

## Next gate

At a separately approved rehearsal only, with the G4 and private path controls installed and verified, the
owner's paper login and 2FA can establish whether option A is operationally sufficient. Broker writes and
execution must remain disabled, the sole existing session must be handled according to the reviewed handover plan,
and all blocked traffic and login results must be recorded. If login is unsuccessful, stop; do not broaden the allowlist
as a workaround. Neither offline capture nor this document permits an order mutation, live login, activation or cutover.
