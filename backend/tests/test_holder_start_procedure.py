"""The holder-only start procedure document must stay consistent with the compose files and must never contain a command that starts the Gateway."""
import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
DOC = (ROOT / "deploy/contabo/HOLDER_START_PROCEDURE.md").read_text()
COMPOSE = (ROOT / "docker-compose.coolify.ibkr-isolated.yml").read_text()
BLOCKS = re.findall(r"```bash\n(.*?)```", DOC, re.S)
CODE = "\n".join(BLOCKS)


def test_the_document_has_commands_and_every_block_is_valid_bash():
    assert len(BLOCKS) >= 9
    for block in BLOCKS:
        assert subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True).returncode == 0, block


def test_only_the_holder_is_ever_started_and_nothing_destructive_is_scripted():
    assert CODE.count("docker start ibkr-namespace-holder") == 1
    for banned in ("docker start ibkr-gateway", "compose up", "compose start", "compose run", "compose down", "docker rm", "volume rm", "network rm",
                   "system prune", "docker stop", "nft ", "sysctl", "iptables", "kill-switch", "kill switch", "--privileged", "restart"):
        assert banned not in CODE, banned
    assert "Never run `docker compose up`" in DOC and "never** started" in DOC


def test_names_and_variables_match_the_compose_file_and_the_validators():
    import sys
    sys.path.insert(0, str(ROOT / "deploy/contabo"))
    import ibkr_egress
    for name in ("olbostrade_contabo_ibkr_settings", "olbostrade_contabo_broker_private", "olbostrade_contabo_ibkr_egress", "ibkr-namespace-holder"):
        assert name in COMPOSE or name in (ibkr_egress.BROKER, ibkr_egress.EGRESS), name
        assert name in DOC
    assert ibkr_egress.BROKER in CODE and ibkr_egress.EGRESS in CODE
    for bridge in ibkr_egress.BRIDGES.values():
        assert f"bridge.name={bridge}" in CODE
    assert CODE.count("enable_icc=false") == 2 and CODE.count("--ipv6=false") == 2 and CODE.count("--internal") == 1
    for var in ("PRIVATE_GATEWAY_IP", "OPS4_PAPER_USER", "OPS4_PASSWORD_FILE"):
        assert var in COMPOSE and var in CODE
    assert "OPS4_HANDOVER_APPROVED" not in CODE                                            # stays at its default, no
    pin = re.search(r"ghcr\.io/gnzsnz/ib-gateway@sha256:[0-9a-f]{64}", COMPOSE).group(0)
    assert pin in CODE


def test_the_expected_holder_facts_match_the_compose_definition():
    holder = COMPOSE.split("ibkr-gateway:", 1)[0]
    for fact in ('user: "65534:65534"', "read_only: true", "cap_drop: [ALL]", 'restart: "no"', "exec sleep 2147483647", "dns: [127.0.0.1]"):
        assert fact in holder, fact
    for expected in ("65534:65534", '["ALL"]', "exec sleep 2147483647", '["127.0.0.1"]'):
        assert expected in DOC
    assert "volumes:" not in holder.split("networks:", 1)[0]                                 # the holder has no mounts


def test_the_blocker_and_the_limits_are_stated():
    for phrase in ("What this does not solve", "veth name also changes at every backend start", "Step (3) before (4) is a decision",
                   "Nothing here has been run", "starts **no vendor", "Stop rule", "not a traffic risk"):
        assert phrase in DOC, phrase


def test_nothing_is_created_or_started_before_the_quarantine_is_verified():
    check = "quarantine_apply.py status"
    gate = next(i for i, block in enumerate(BLOCKS) if check in block)
    assert "set -euo pipefail" in BLOCKS[gate]                      # status exits non-zero unless verified
    assert CODE.index("git clone") < CODE.index(check)              # it runs from the fresh clone
    for creating in ("docker network create", "docker start ibkr-namespace-holder"):
        assert CODE.index(check) < CODE.index(creating), creating
    starting = next(b for b in BLOCKS if "docker start ibkr-namespace-holder" in b)
    assert "set -euo pipefail" in starting
    assert starting.index(check) < starting.index("docker start ibkr-namespace-holder")   # checked again at the start
    assert "RESULT: verified_present" in DOC and "cannot proceed until" in DOC
