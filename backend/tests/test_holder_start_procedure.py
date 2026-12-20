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
    assert all(b.startswith("set -euo pipefail") for b in BLOCKS)
    for block in BLOCKS:
        assert subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True).returncode == 0, block


def test_only_the_holder_is_ever_started_and_nothing_destructive_is_scripted():
    assert CODE.count('docker start "$HOLDER_ID"') == 1 and CODE.count("docker start") == 1
    for banned in ("docker start ibkr-gateway", "compose up", "compose start", "compose run", "compose down", "docker rm", "volume rm", "network rm",
                   "system prune", "docker stop", "nft ", "sysctl", "iptables", "kill-switch", "kill switch", "--privileged", "restart",
                   "rm -rf", "rm -r", "|| true", "git pull", " mv ", "--force"):
        assert banned not in CODE, banned
    assert not [ln for ln in CODE.splitlines() if ln.lstrip().startswith("test ") and "&&" in ln], "a failed `test` before && does not stop a set -e script"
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
    for expected in ("65534:65534", '["ALL"]', "exec sleep 2147483647", '["127.0.0.1"]', '["no-new-privileges:true"]', "net.ipv6.conf.all.disable_ipv6", "net.ipv6.conf.default.disable_ipv6"):
        assert expected in DOC
    assert "volumes:" not in holder.split("networks:", 1)[0]                                 # the holder has no mounts


def test_the_blocker_and_the_limits_are_stated():
    for phrase in ("What this does not solve", "veth name changes at every start", "withdrawn", "BLOCKED", "Do not run steps 4 to 8",
                   "Nothing else here has been run", "starts **no vendor", "Stop rule", "not a traffic risk", "br_netfilter", "waive"):
        assert phrase in DOC, phrase


def test_the_holder_facts_are_compared_with_the_compose_definition_for_security_and_sysctls():
    holder = COMPOSE.split("ibkr-gateway:", 1)[0]
    assert "no-new-privileges:true" in holder and 'net.ipv6.conf.all.disable_ipv6: "1"' in holder and 'net.ipv6.conf.default.disable_ipv6: "1"' in holder
    assert "gateway_egress" in holder and "broker:" in holder                                # the two attachments step 6 asserts


def test_the_secret_is_created_exclusively_and_the_start_compares_identity_first():
    assert "set -o noclobber" in CODE and 'test ! -e "$SECRET"' in CODE and 'test ! -L "$SECRET"' in CODE
    assert '"regular file root root 400 1"' in CODE
    start = CODE.index('docker start "$HOLDER_ID"')
    before = CODE[:start]
    assert before.rindex('test "$(docker inspect -f \'{{.Id}}\' ibkr-namespace-holder)" = "$HOLDER_ID"') > before.rindex("HOLDER_HASH=")
    assert "sha256sum" in before and 'test "$(docker inspect -f \'{{.State.Status}}\' "$HOLDER_ID")" = created' in before
