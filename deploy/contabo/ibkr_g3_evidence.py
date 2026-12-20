"""Item 2. Offline DNS evidence review only. Never resolves or installs mappings."""
from ibkr_vendor_dns_lab import CONTROL, decode_record
from ibkr_namespace_policy import static_hosts

PRIMARY = "cdc1.ibllc.com"


def review_capture(controls, questions, reviewed_records):
    """Consume separated control and vendor query lines in the lab's wire format.

    Caller must independently verify capture provenance, G2 and completeness.
    A matching name alone cannot approve a destination or prove login readiness.
    """
    if not isinstance(controls, list) or not isinstance(questions, list):
        raise ValueError("separate capture lists required")
    if {_question(line) for line in controls} != {("TCP", CONTROL), ("UDP", CONTROL)}:
        raise ValueError("missing or unexpected controls")
    if not questions:
        return {"result": "controls_only", "candidate_hosts": [], "activation": False}
    names = set()
    for line in questions:
        _, name = _question(line)
        names.add(name)
    if names != {PRIMARY} or reviewed_records != [{"hostname": PRIMARY, "ipv4": "8.17.22.31"}]:
        raise ValueError("review required for DNS or destination drift")
    return {"result": "candidate_only", "candidate_hosts": static_hosts(reviewed_records), "activation": False}


def _question(line):
    proto, name = decode_record(line)
    packet = bytes.fromhex(line.split()[1])
    # One ordinary IPv4 Internet question, no answers or extra sections.
    if (packet[2] & 0xf8 or packet[6:12] != bytes(6) or
            len(packet) != 12 + len(name) + 2 + 4 or packet[-4:] != bytes.fromhex("00010001")):
        raise ValueError("unsupported DNS question")
    return proto, name
