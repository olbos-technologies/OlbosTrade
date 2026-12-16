"""Offline endpoint policy and startup contract; no host mutation."""
import ipaddress
import re

def validate(expected, actual):
    if set(expected)!={"diag","gateway"} or set(actual)!=set(expected):
        raise ValueError("membership drift")
    for role, item in expected.items():
        if set(item)!={"id","network","endpoint","veth","mac","ip"} or item!=actual[role]:
            raise ValueError("endpoint drift")
        if any(not re.fullmatch("[0-9a-f]{64}",item[k]) for k in ("id","network","endpoint")):
            raise ValueError("immutable identity required")
        if not re.fullmatch("[a-zA-Z0-9_]{1,15}",item["veth"]):
            raise ValueError("invalid interface")
        if not re.fullmatch("[0-9a-f]{2}(:[0-9a-f]{2}){5}",item["mac"]):
            raise ValueError("invalid MAC")
        if not ipaddress.IPv4Address(item["ip"]) in ipaddress.IPv4Network("10.0.0.0/8"):
            raise ValueError("invalid private address")
    a,b=expected.values()
    if a["network"]!=b["network"] or any(a[k]==b[k] for k in ("id","endpoint","veth","mac","ip")):
        raise ValueError("endpoint collision")

def render(expected, actual, bridge):
    validate(expected,actual)
    if not re.fullmatch("[a-zA-Z0-9_]{1,15}",bridge):
        raise ValueError("invalid bridge")
    a,b=expected["diag"],expected["gateway"]
    def rule(src,dst,port,state):
        return (f'iifname "{src["veth"]}" oifname "{dst["veth"]}" '
                f'ether saddr {src["mac"]} ether daddr {dst["mac"]} '
                f'ip saddr {src["ip"]} ip daddr {dst["ip"]} '
                f'tcp {port} 4004 ct state {state} counter accept')
    return ("table bridge ops46_endpoint {\n chain forward {\n"
            " type filter hook forward priority -300; policy accept;\n "
            +rule(a,b,"dport","{ new, established }")+"\n "
            +rule(b,a,"sport","established")+"\n"
            +f' meta ibrname "{bridge}" counter drop\n meta obrname "{bridge}" counter drop\n'
            +" }\n}\n")

def verify_start(expected_hash, actual_hash, expected, actual, guard_ready):
    validate(expected,actual)
    if not re.fullmatch("[0-9a-f]{64}",expected_hash) or actual_hash!=expected_hash or guard_ready is not True:
        raise ValueError("startup prerequisites unavailable")
    # No code in this candidate starts a gateway.
    return True
