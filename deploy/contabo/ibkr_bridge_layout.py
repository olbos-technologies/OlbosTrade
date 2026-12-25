"""Offline compatibility-filter layout verification for the shared-host path.

Inputs are independently observed iptables -S snapshots and the canonical
owned-chain rules from an isolated scratch render. No subprocesses, firewall
operations, host access, activation, or release code.
"""
import hashlib
import json
import shlex

CHAIN = "OLBOS_IBKR_BRIDGE"
HOOK = "-A DOCKER-USER -i olbosibkr0 -o olbosibkr0 -j " + CHAIN
ACTIVATION_AUTHORIZED = False


def _lines(text):
    if not isinstance(text, str) or not text or len(text) > 2_000_000:
        raise ValueError("missing or oversized filter snapshot")
    lines = text.splitlines()
    tokens = []
    for line in lines:
        try:
            args = shlex.split(line)
        except ValueError as exc:
            raise ValueError("malformed filter snapshot") from exc
        if (len(args) < 2 or args[0] not in ("-P", "-N", "-A")
                or (args[0] == "-N" and len(args) != 2)
                or (args[0] == "-P" and len(args) != 3)
                or (args[0] == "-A" and len(args) < 3)):
            raise ValueError("malformed filter snapshot")
        tokens.append(args)
    return lines, tokens


def baseline(text):
    """Refuse unknown ordering, missing chains or any existing owned state."""
    lines, tokens = _lines(text)
    declarations = [a[1] for a in tokens if a[0] in ("-N", "-P")]
    if len(set(declarations)) != len(declarations):
        raise ValueError("duplicate chain declaration")
    if not {"FORWARD", "DOCKER-USER", "DOCKER-FORWARD"} <= set(declarations):
        raise ValueError("missing Docker forwarding chains")
    if any(a[0] == "-A" and a[1] not in declarations for a in tokens):
        raise ValueError("rule in undeclared chain")
    if [a for a in tokens if a[:2] == ["-P", "FORWARD"]] != [["-P", "FORWARD", "DROP"]]:
        raise ValueError("unexpected FORWARD policy")
    for name in ("DOCKER-USER", "DOCKER-FORWARD"):
        if ["-N", name] not in tokens:
            raise ValueError("unexpected Docker chain type")
    forward = [a for a in tokens if a[:2] == ["-A", "FORWARD"]]
    required = [["-A", "FORWARD", "-j", name] for name in ("DOCKER-USER", "DOCKER-FORWARD")]
    if forward[:2] != required or any(forward.count(a) != 1 for a in required):
        raise ValueError("unexpected Docker forwarding order")
    # Refuse even a quoted mention of our reserved name. Conservative rather
    # than attempting to recover existing rules whose ownership is unknown.
    if any(CHAIN in line for line in lines):
        raise ValueError("owned chain or reference already exists")
    return tuple(lines)


def verify_installed(before, observed, canonical_owned):
    """Require exact first hook, exact ordered owned rules, no unrelated drift.

    canonical_owned must come from independent scratch rendering, never from
    the installed chain itself. This checks the filter snapshot only, not nft
    guards, endpoint identity, kernel backend, or permission to release.
    """
    old = baseline(before)
    owned_lines, owned_tokens = _lines(canonical_owned)
    if (len(owned_lines) != 4 or owned_tokens[0] != ["-N", CHAIN]
            or any(a[:2] != ["-A", CHAIN] for a in owned_tokens[1:])
            or owned_tokens[-1] != ["-A", CHAIN, "-j", "DROP"]):
        raise ValueError("unexpected canonical owned chain")
    lines, tokens = _lines(observed)
    own = [line for line, a in zip(lines, tokens) if a[1] == CHAIN]
    if own != owned_lines:
        raise ValueError("owned rules differ from canonical scratch render")
    user = [line for line, a in zip(lines, tokens) if a[:2] == ["-A", "DOCKER-USER"]]
    if not user or user[0] != HOOK or user.count(HOOK) != 1:
        raise ValueError("owned hook absent, duplicated or not first")
    remainder = tuple(line for line, a in zip(lines, tokens)
                      if a[1] != CHAIN and line != HOOK)
    if remainder != old or any(CHAIN in line for line in remainder):
        raise ValueError("unrelated filter rules changed")
    return hashlib.sha256(json.dumps({"baseline": old, "installed": lines,
                                      "canonical_owned": owned_lines},
                                     sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def rebaseline(before, observed, canonical_owned):
    """(new baseline text, added lines, removed lines) after Docker added or removed other applications' networks.

    Only Docker's own chains may differ, never DOCKER-USER, and no differing line may name our bridges or subnets. Our chain and hook
    must be intact and the Docker forwarding order unchanged. Returns evidence for the owner to read; approves nothing.
    """
    old = baseline(before)
    lines, tokens = _lines(observed)
    new = [line for line, a in zip(lines, tokens) if a[1] != CHAIN and line != HOOK]
    text = "\n".join(new) + "\n"
    baseline(text)
    verify_installed(text, observed, canonical_owned)
    added = [line for line in new if line not in old]
    removed = [line for line in old if line not in new]
    for line in added + removed:
        chain = shlex.split(line)[1]
        if not chain.startswith("DOCKER") or chain == "DOCKER-USER":
            raise ValueError("a rule outside Docker's own chains changed")
        if any(name in line for name in ("olbosibkr", "10.250.240.", "10.250.241.")):
            raise ValueError("a rule for the private networks changed")
    if [x for x in new if x in old] != [x for x in old if x in new]:
        raise ValueError("existing rules were reordered or repeated")
    return text, added, removed


def verify_removed(before, observed):
    """Verify exact restoration; never delete or restore rules in this module."""
    if baseline(before) != baseline(observed):
        raise ValueError("original filter layout not restored")
