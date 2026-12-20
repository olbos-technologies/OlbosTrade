"""Offline G3 evidence review. No resolution, installation or activation.

Use a downloaded artifact from the independently verified successful workflow run.
G2 records are operator-reviewed inputs, not proof of DNS ownership by this parser.
"""
import re

from ibkr_vendor_dns_lab import IMAGE, VENDOR_APPROVAL, VENDOR_CMD, WINDOW_SECONDS, QTYPES, CONTROL, SEED_SECTIONS, seed_summary
from ibkr_namespace_policy import static_hosts


def review_capture(report, reviewed_records, *, run_id, sha, conclusion, seed_peer="none", seed_section=None):
    """Validate the real vendor summary; the controls pass before this report is emitted."""
    if not isinstance(reviewed_records, list):
        raise ValueError("reviewed records must be a list")
    if not isinstance(run_id, str) or not re.fullmatch(r"[1-9][0-9]*", run_id):
        raise ValueError("invalid independently checked run id")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid independently checked commit")
    empty = {"result": "inconclusive", "candidate_hosts": [], "unreviewed_names": [], "activation": False}
    if report is None:
        return empty
    if not isinstance(report, dict):
        raise ValueError("invalid report")
    if report.get("provenance") != {"image": IMAGE, "run_id": run_id, "sha": sha,
                                   "approval": VENDOR_APPROVAL, "attempt": "1", "ref": "refs/heads/main"}:
        raise ValueError("capture provenance mismatch")
    if seed_peer not in ("none", "seeded") or (seed_peer == "seeded" and seed_section not in SEED_SECTIONS) or (seed_peer == "none" and seed_section is not None):
        raise ValueError("invalid independently checked seed inputs")
    if report.get("seed") != seed_summary(seed_peer, seed_section):
        raise ValueError("capture seed mismatch")
    readback = report.get("jts_peer_region_after")
    if not isinstance(readback, list) or len(readback) > 10 or any(not isinstance(line, str) or not re.fullmatch(r"(Peer|Region)=[A-Za-z0-9._:-]{1,80}|\(unexpected line\)", line) for line in readback):
        raise ValueError("invalid settings readback")
    if seed_peer == "seeded" and sorted(readback) != ["Peer=cdc1.ibllc.com:4001", "Region=usr"]:
        raise ValueError("seed configuration did not survive vendor startup")
    if report.get("vendor_cmd") != VENDOR_CMD or report.get("window_seconds") != WINDOW_SECONDS:
        raise ValueError("wrong vendor capture window")
    names, protocols, qtypes = (report.get(k) for k in ("names", "protocols", "qtypes"))
    queries, malformed = report.get("queries"), report.get("malformed")
    if (not isinstance(names, list) or any(not isinstance(n, str) or len(n) > 253 or n == CONTROL
            or not all(re.fullmatch(r"[a-z0-9_-]{1,63}", part) for part in n.split(".")) for n in names)
            or len(set(names)) != len(names) or not isinstance(protocols, list)
            or any(p not in ("TCP", "UDP") for p in protocols) or len(set(protocols)) != len(protocols)
            or not isinstance(qtypes, dict) or set(qtypes) != set(names)
            or type(queries) is not int or type(malformed) is not int or malformed < 0
            or queries < 2 + malformed or not isinstance(report.get("processes"), list)
            or any(not isinstance(p, str) for p in report["processes"])):
        raise ValueError("malformed capture summary")
    for kinds in qtypes.values():
        if (not isinstance(kinds, list) or not kinds or any(not isinstance(k, str) or
                (k not in QTYPES.values() and not re.fullmatch(r"TYPE[0-9]{1,5}", k)) for k in kinds)
                or len(set(kinds)) != len(kinds)):
            raise ValueError("malformed query types")
    if queries < 2 + malformed + sum(len(k) for k in qtypes.values()) or bool(names) != bool(protocols):
        raise ValueError("inconsistent capture counts")
    if conclusion != "success" or malformed or not names:
        return {**empty, "unreviewed_names": sorted(names)}
    records = {}
    for r in reviewed_records:
        if (not isinstance(r, dict) or set(r) != {"hostname", "ipv4", "g2_verified", "evidence"}
                or r["g2_verified"] is not True or not isinstance(r["evidence"], str) or not r["evidence"].strip()
                or not isinstance(r["hostname"], str) or r["hostname"] in records):
            raise ValueError("explicit unique G2-reviewed record required")
        record = {"hostname": r["hostname"], "ipv4": r["ipv4"]}
        static_hosts([record])
        records[r["hostname"]] = record
    unresolved = sorted(n for n in names if not set(qtypes[n]) <= {"A", "AAAA"}
                        or ("A" in qtypes[n] and n not in records)
                        or (n not in records))  # AAAA is informative; never grants IPv6
    # Do not produce a usable subset when the observed bootstrap path remains unresolved.
    candidate = [] if unresolved else [records[n] for n in names if "A" in qtypes[n]]
    return {"result": "review_required" if unresolved or not candidate else "candidate_only",
            "candidate_hosts": static_hosts(candidate), "unreviewed_names": unresolved,
            "activation": False}


def review_primary_capture(report, primary_records, reviewed_records, **run):
    """Bind the actual reviewed primary-only file to independent G2 evidence.

    Caller must obtain the file from the reviewed commit and verify the run
    and evidence out of band. No DNS lookup or policy change occurs here.
    """
    if (not isinstance(primary_records, list) or len(primary_records) != 1
            or not isinstance(primary_records[0], dict)
            or set(primary_records[0]) != {"hostname", "ipv4"}
            or primary_records[0]["hostname"] != "cdc1.ibllc.com"
            or not isinstance(reviewed_records, list) or len(reviewed_records) != 1
            or not isinstance(reviewed_records[0], dict)
            or {k: reviewed_records[0].get(k) for k in ("hostname", "ipv4")} != primary_records[0]):
        raise ValueError("primary record and independent G2 review must match")
    return review_capture(report, reviewed_records, **run)


def review_seed_experiment(baseline, seeded, primary_records, reviewed_records, *, baseline_run, seeded_run,
                           capture_code_unchanged):
    """Compare distinct independently verified runs; never emit a usable policy.

    The caller must independently verify the workflow, image and capture-source
    diff when commits differ. A regional DNS switch is not a successful login.
    """
    if (not isinstance(baseline_run, dict) or not isinstance(seeded_run, dict)
            or set(baseline_run) != {"run_id", "sha", "conclusion"}
            or set(seeded_run) != {"run_id", "sha", "conclusion"}
            or baseline_run["run_id"] == seeded_run["run_id"]
            or capture_code_unchanged is not True):
        raise ValueError("distinct reviewed comparable runs required")
    a = review_primary_capture(baseline, primary_records, reviewed_records, **baseline_run)
    b = review_primary_capture(seeded, primary_records, reviewed_records, **seeded_run,
                               seed_peer="seeded", seed_section="Communication")
    result = {"regional_selection_observed": False, "activation": False, "candidate_hosts": [],
              "baseline_unreviewed_names": a["unreviewed_names"], "seeded_unreviewed_names": b["unreviewed_names"],
              "live_login_verified": False}
    if a["result"] == "inconclusive" or b["result"] == "inconclusive":
        return result
    before, after = set(baseline["names"]), set(seeded["names"])
    result["regional_selection_observed"] = (
        baseline["jts_peer_region_after"] == []
        and "ndc1.ibllc.com" in before and "cdc1.ibllc.com" not in before
        and "cdc1.ibllc.com" in after and "ndc1.ibllc.com" not in after
        and "A" in baseline["qtypes"]["ndc1.ibllc.com"]
        and "A" in seeded["qtypes"]["cdc1.ibllc.com"])
    return result
