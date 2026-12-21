"""Offline compatibility-apply plan. No host commands, authorization or writes.

This binds the reviewed endpoint inventory, two independently supplied filter
reads, the dedicated network configuration and exact policy data. It is not
the operational installer: scratch canonicalization, live revalidation,
quarantine containment and ownership-safe rollback remain prerequisites.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

import ibkr_br_netfilter_candidate as candidate
import ibkr_bridge_layout as layout
import ibkr_namespace_policy as namespace
from ibkr_private_candidate import validate_private_networks

ACTIVATION_AUTHORIZED = False


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _replace(family, name, rules):
    # The actual installer must maintain quarantine before any application.
    return f"table {family} {name}\ndelete table {family} {name}\n" + rules


@dataclass(frozen=True)
class CompatibilityPlan:
    """Immutable policy data, not executable authority."""
    host_nft: str
    namespace_nft: str
    filter_baseline: tuple[str, ...]
    owned_chain: str
    owned_rules: tuple[tuple[str, ...], ...]
    hook: tuple[str, ...]
    identity_json: str

    @property
    def digest(self):
        payload = {
            "host_nft": self.host_nft, "namespace_nft": self.namespace_nft,
            "filter_baseline": self.filter_baseline, "owned_chain": self.owned_chain,
            "owned_rules": self.owned_rules, "hook": self.hook,
            "identity": json.loads(self.identity_json),
        }
        return hashlib.sha256(("compatibility-plan-v1|" + _canonical(payload)).encode()).hexdigest()


def prepare(*, records, expected, actual, networks, interface, holder_pid,
            holder_netns, filter_before, filter_recheck):
    """Render from verified-input candidates; the caller must prove freshness.

    In particular, two provided strings do not prove two real host reads.
    A future installer must collect the facts under the lock, independently
    canonicalize the owned chain in scratch, then rederive the digest and
    compare the complete filter snapshot immediately before mutation.
    """
    if (not isinstance(holder_pid, str) or not re.fullmatch(r"[1-9][0-9]{1,6}", holder_pid)
            or int(holder_pid) <= 1 or not isinstance(holder_netns, str)
            or not re.fullmatch(r"net:\[[1-9][0-9]*\]", holder_netns)):
        raise ValueError("holder process/namespace identity not verified")
    before = layout.baseline(filter_before)
    if layout.baseline(filter_recheck) != before:
        raise ValueError("filter baseline changed; new plan required")

    rendered = candidate.render(records, expected, actual)
    if rendered["activation_authorized"] is not False or rendered["owned_chain"] != layout.CHAIN:
        raise ValueError("unexpected compatibility renderer contract")
    hook = tuple(rendered["docker_user_hook"])
    if "-A DOCKER-USER " + " ".join(hook) != layout.HOOK:
        raise ValueError("unexpected owned hook")
    rules = tuple(tuple(rule) for rule in rendered["owned_chain_rules"])
    if len(rules) != 3 or rules[-1] != ("-j", "DROP"):
        raise ValueError("unexpected owned chain shape")
    evidence = validate_private_networks(actual["backend"], actual["gateway"], networks)
    roles = {"diag": actual["backend"], "gateway": actual["gateway"]}
    ns = namespace.render(records, expected=roles, actual=roles, interface=interface)
    host = _replace("inet", "olbos_ibkr_guard", rendered["inet_guard"]) + rendered["l2_guard"]
    ns = _replace("inet", namespace.TABLE, ns)
    identity = _canonical({
        "records": records, "endpoints": actual, "network_evidence": evidence,
        "interface": interface, "holder_pid": holder_pid, "holder_netns": holder_netns,
    })
    return CompatibilityPlan(host, ns, before, layout.CHAIN, rules, hook, identity)


def check_baseline(plan, current):
    """Refuse any unrelated filter drift before an eventual apply."""
    if layout.baseline(current) != plan.filter_baseline:
        raise ValueError("filter baseline changed; re-plan and obtain fresh approval")


def check_rollback(plan, current):
    """Do not report successful rollback until the entire baseline matches."""
    layout.verify_removed("\n".join(plan.filter_baseline) + "\n", current)
