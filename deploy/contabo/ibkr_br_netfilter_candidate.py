"""Offline candidate for the br_netfilter + Docker iptables compatibility path.

No CLI, commands, mutation or activation. Not called by firewall_apply.
The returned rules must be tested together with L2, inet, namespace,
Docker and UFW on an isolated Docker host before operational integration.
"""
from __future__ import annotations

import ibkr_egress
import ibkr_private_path

CHAIN = "OLBOS_IBKR_BRIDGE"
BRIDGE = ibkr_egress.BRIDGES[ibkr_egress.BROKER]
PORT = str(ibkr_private_path.PORT)
ACTIVATION_AUTHORIZED = False


def _inet_rule(src, dst, port, states, direction):
    # The exact MAC/veth match is independently enforced by the existing
    # bridge table. This inet exception is deliberately not sufficient alone.
    return (f'        iifname "{BRIDGE}" oifname "{BRIDGE}" '
            f'ip saddr {src["ip"]} ip daddr {dst["ip"]} '
            f'tcp {port} {PORT} ct state {states} ct direction {direction} counter accept\n')


def _user_rule(src, dst, port, states, direction):
    # Structured arguments, not an installation command. Only traversing
    # the exact reciprocal bridge ports can reach these two permits.
    return ["-i", BRIDGE, "-o", BRIDGE,
            "-m", "physdev", "--physdev-is-bridged",
            "--physdev-in", src["veth"], "--physdev-out", dst["veth"],
            "-s", src["ip"] + "/32", "-d", dst["ip"] + "/32",
            "-p", "tcp", "--" + port, PORT,
            "-m", "conntrack", "--ctstate", states, "--ctdir", direction,
            "-j", "ACCEPT"]


def render(records, expected, actual):
    """Derive a non-operational candidate; never accept unbound identities."""
    backend, gateway = ibkr_private_path.inventory(expected, actual)
    if any(p["veth"] in ibkr_egress.BRIDGES.values() for p in (backend, gateway)):
        raise ValueError("endpoint cannot be a bridge")
    text = ibkr_egress.render(records)
    inet = text[:text.index("table bridge ")]
    marker = f'        iifname "{BRIDGE}" counter drop\n'
    if inet.count(marker) != 1:
        raise ValueError("inet guard structure drift")
    permits = (
        _inet_rule(backend, gateway, "dport", "{ new, established }", "original")
        + _inet_rule(gateway, backend, "sport", "established", "reply")
    )
    # Keep both original blanket broker drops and every egress/input/output
    # rule; permit exact IPv4 TCP flow in front of those two drops only.
    inet = inet.replace(marker, permits + marker, 1)
    return {
        "activation_authorized": ACTIVATION_AUTHORIZED,
        "inet_guard": inet,
        "l2_guard": ibkr_private_path.render(expected, actual),
        "docker_user_hook": ["-i", BRIDGE, "-o", BRIDGE, "-j", CHAIN],
        "owned_chain": CHAIN,
        "owned_chain_rules": [
            _user_rule(backend, gateway, "dport", "NEW,ESTABLISHED", "ORIGINAL"),
            _user_rule(gateway, backend, "sport", "ESTABLISHED", "REPLY"),
            ["-j", "DROP"],
        ],
    }
