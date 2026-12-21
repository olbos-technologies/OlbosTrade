"""Offline pre-attachment quarantine for the two dedicated IBKR bridges.

No CLI, subprocess, installation, removal or approval. The policy is a
separate unconditional drop layer; later exact-flow permits cannot override
a drop here. Runtime validation in an isolated Docker lab is mandatory.
"""
from ibkr_egress import BRIDGES

TABLE = "olbos_ibkr_quarantine"
ACTIVATION_AUTHORIZED = False


def render():
    """Two scoped tables, replaced together in a single nft transaction."""
    bridges = ", ".join(f'"{name}"' for name in sorted(BRIDGES.values()))
    return f"""table inet {TABLE}
delete table inet {TABLE}
table bridge {TABLE}
delete table bridge {TABLE}
table inet {TABLE} {{
    chain quarantine_input {{
        type filter hook input priority -310; policy accept;
        iifname {{ {bridges} }} counter drop
    }}
    chain quarantine_output {{
        type filter hook output priority -310; policy accept;
        oifname {{ {bridges} }} counter drop
    }}
    chain quarantine_forward {{
        type filter hook forward priority -310; policy accept;
        iifname {{ {bridges} }} counter drop
        oifname {{ {bridges} }} counter drop
    }}
}}
table bridge {TABLE} {{
    chain quarantine_input {{
        type filter hook input priority -350; policy accept;
        meta ibrname {{ {bridges} }} counter drop
    }}
    chain quarantine_output {{
        type filter hook output priority -350; policy accept;
        meta obrname {{ {bridges} }} counter drop
    }}
    chain quarantine_forward {{
        type filter hook forward priority -350; policy accept;
        meta ibrname {{ {bridges} }} counter drop
        meta obrname {{ {bridges} }} counter drop
    }}
}}
"""
