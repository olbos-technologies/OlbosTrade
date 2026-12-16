"""Offline candidate for the future dedicated broker bridge.

Not integrated into OPS-4 firewall installation. No mutation or IO.
Use only after separately approved static address/MAC/endpoint binding.
"""
import ipaddress

def broker_bridge_rules(backend_ip, gateway_ip, backend_mac, gateway_mac):
    import re
    a, b = (ipaddress.IPv4Address(x) for x in (backend_ip, gateway_ip))
    if a == b or not all(x in ipaddress.IPv4Network("10.0.0.0/8") for x in (a,b)):
        raise ValueError("distinct reviewed RFC1918 endpoints required")
    if any(not re.fullmatch(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}", m) for m in (backend_mac,gateway_mac)) or backend_mac == gateway_mac:
        raise ValueError("distinct reviewed MACs required")
    # This fragment is deliberately not a deployable ruleset. Existing OPS-4
    # bridge chain drops all forwarding; a future atomic replacement must
    # account for ARP, conntrack, per-veth identity and both existing tables.
    return {"bridge": "olbosibkr0", "backend_ipv4": str(a), "gateway_ipv4": str(b),
            "backend_mac": backend_mac, "gateway_mac": gateway_mac,
            "protocol": "tcp", "destination_port": 4004,
            "return_traffic": "established_only", "default": "deny",
            "activation_authorized": False}
