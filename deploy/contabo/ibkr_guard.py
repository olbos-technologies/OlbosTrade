"""OPS-4.4 candidate: explicit-ID host monitor, never starts a container.

Not installed automatically. Polling is not an atomic network kill switch.
"""
import argparse
import hashlib
import json
import re
import subprocess
import time
from pathlib import Path
from ibkr_egress import BRIDGES, validate_gateway

TABLES = (("inet", "olbos_ibkr_guard"), ("bridge", "olbos_ibkr_l2"))


def normalized(value):
    """Ignore only volatile nft handles/counter totals, not rule ordering."""
    if isinstance(value, list):
        return [normalized(v) for v in value]
    if isinstance(value, dict):
        return {k: normalized(v) for k, v in value.items()
                if k not in ("handle", "packets", "bytes", "metainfo")}
    return value


def fingerprint(doc):
    entries = [e for e in doc["nftables"] if "metainfo" not in e]
    if not entries:
        raise ValueError("empty ruleset")
    return hashlib.sha256(json.dumps(normalized(entries), sort_keys=True,
                                      separators=(",", ":")).encode()).hexdigest()


def command(*args):
    return subprocess.check_output(args, text=True, timeout=5, stderr=subprocess.DEVNULL)


def snapshot(cid, read=command):
    # Docker inspect format restricts output to metadata, not Config.Env.
    fmt = '{"Id":{{json .Id}},"NetworkSettings":{{json .NetworkSettings}},"HostConfig":{{json .HostConfig}},"State":{{json .State}}}'
    c = json.loads(read("docker", "inspect", "--type", "container", "--format", fmt, cid))
    if c["Id"] != cid or not c["State"]["Running"]:
        raise ValueError("identity or running state changed")
    validate_gateway(json.loads(read("docker", "network", "inspect", *BRIDGES)), c)
    host = c["HostConfig"]
    if host.get("RestartPolicy", {}).get("Name") != "no":
        raise ValueError("restart policy changed")
    if host.get("Dns") != ["127.0.0.1"]:
        raise ValueError("DNS settings changed")
    return {family + "/" + table: fingerprint(json.loads(
        read("nft", "-j", "list", "table", family, table))) for family, table in TABLES}


def verify_once(cid, expected, read=command, kill=None):
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise ValueError("full immutable container ID required")
    if kill is None:
        kill = lambda target: read("docker", "kill", "--signal", "KILL", target)
    try:
        if set(expected) != {f+"/"+t for f,t in TABLES} or snapshot(cid, read) != expected:
            raise ValueError("firewall integrity mismatch")
    except Exception:
        # Do not print inspect output or exceptions containing host metadata.
        # Failure of kill is deliberately fatal and must alert an operator.
        kill(cid)
        raise RuntimeError("guard failed; kill requested; manual verification required") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container-id", required=True)
    parser.add_argument("--expected", type=Path, required=True)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    # Missing/unreadable baseline is itself a failure, not trust-on-first-use.
    try:
        expected = json.loads(args.expected.read_text())
    except Exception:
        expected = {}
    while True:
        verify_once(args.container_id, expected)
        if args.once:
            return
        time.sleep(1)


if __name__ == "__main__":
    main()
