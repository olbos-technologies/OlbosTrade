# G3 — offline Gateway DNS capture

Purpose: learn which DNS names the pinned Gateway image (`ghcr.io/gnzsnz/ib-gateway@sha256:5b91c20f…`) asks for, **offline**, so the Contabo fixed host mappings / allowlist (`ibkr_namespace_policy.static_hosts`, `ibkr_egress`) can be derived from evidence rather than trial on the real network (D1).

## What runs

`.github/workflows/ibkr-offline-dns-capture.yml` → `deploy/contabo/ibkr_vendor_dns_lab.py` with `OPS4_DNS_CAPTURE_APPROVAL=D1-OFFLINE-ONCE`, GitHub-hosted runner only, `main` only, first attempt only, protected environment `ops4-offline-capture`.

1. Offline controls (same as the controls-only workflow): `--network=none`, only `lo`, no routes, loopback-only resolver, dummy credentials, caps dropped, no mounts, no ports; DNS sink positive control over UDP and TCP.
2. `docker exec --detach` of `/home/ibgateway/scripts/run.sh` (the image Cmd; Entrypoint is null) in that same container. The sink is already listening, so early queries are not lost.
3. 150 s window, re-attesting the namespace every 5 s; abort on drift, dead sink, or a capture log over 4 MiB.
4. `docker rm -f -v`, then verify the container is gone. The vendor process cannot outlive it.
5. Output: `g3-dns-names` artifact and step summary — sorted names, per-name query types (A, AAAA, …), protocols seen, query/malformed counts, `docker top` of the container, and a `provenance` block (pinned image, run id, commit, approval, attempt, ref) so a review can require the controls and the capture to come from one run.

An empty capture fails the run: it means inconclusive, never "the Gateway needs no names".

## Limits (read before using the result)

- The sink answers NXDOMAIN to everything. A lower bound: names asked only after a successful earlier lookup are not seen. Treat the list as candidates and re-run/extend only with review.
- IP literals are never resolved, so they never appear. Those are covered by the G2 address allowlist (`cdc1.ibllc.com` → `8.17.22.31`, 4000/4001), not by this capture.
- Nothing is applied automatically. A human maps accepted names to addresses and updates the allowlist in a reviewed PR.
- It does not test login, 2FA, or any broker behaviour; credentials are dummy values and there is no route out.

## Owner prerequisites

Create the GitHub environment `ops4-offline-capture` with a required reviewer, then dispatch the workflow from `main`. Run the controls-only workflow first if it has not been run yet. This file and the workflow do not authorise anything on either server.
