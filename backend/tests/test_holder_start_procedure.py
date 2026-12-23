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
        assert f"bridge={bridge} " in CODE
    assert "internal=true ipv6=false bridge=olbosibkr0 icc=false" in CODE
    assert "internal=false ipv6=false bridge=olbosibkr1 icc=false" in CODE
    assert "docker network create" not in CODE                          # the existing topology is required, never made here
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


MUTATIONS = ("seed.py --volume olbostrade_contabo_ibkr_settings --execute", "--profile paper-handover create",
             "docker start ibkr-namespace-holder")
FACTS = {"olbostrade_contabo_broker_private": "bridge internal=true ipv6=false bridge=olbosibkr0 icc=false",
         "olbostrade_contabo_ibkr_egress": "bridge internal=false ipv6=false bridge=olbosibkr1 icc=false"}


def _run(tmp_path, block, *, quarantine_ok, facts=FACTS):
    """Execute one documented block with stubbed docker and python3, returning (exit code, what ran)."""
    bin_dir, log = tmp_path / "bin", tmp_path / "log"
    bin_dir.mkdir(exist_ok=True)
    log.write_text("")
    cases = "".join(f'  *" {name}") echo "{name} {value}" ;;\n' for name, value in facts.items())
    (bin_dir / "docker").write_text(f'#!/bin/bash\necho "docker $*" >> {log}\nif [ "$1 $2" = "network inspect" ]; then case " $*" in\n{cases}  esac; fi\n')
    (bin_dir / "python3").write_text(
        f'#!/bin/bash\necho "python3 $*" >> {log}\ncase "$*" in *quarantine_apply.py*) exit {0 if quarantine_ok else 1} ;; esac\n')
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    script = block.replace("/root/olbos-holder-start", str(tmp_path)).replace("<gateway-ip>", "10.0.0.2").replace("<paper-username>", "u")
    done = subprocess.run(["bash", "-c", script], env={"PATH": f"{bin_dir}:/usr/bin:/bin"}, text=True, capture_output=True, timeout=30)
    return done.returncode, log.read_text()


def test_every_mutating_block_does_nothing_when_the_quarantine_check_fails(tmp_path):
    for mutation in MUTATIONS:
        block = next(b for b in BLOCKS if mutation in b)
        assert block.index("quarantine_apply.py status") < block.index(mutation), mutation
        code, ran = _run(tmp_path, block, quarantine_ok=False)
        assert code != 0 and mutation not in ran, (mutation, ran)
        # positive control: the same block does reach the action when the check passes
        code, ran = _run(tmp_path, block, quarantine_ok=True)
        assert mutation in ran, (mutation, ran)


def test_no_command_that_creates_or_starts_is_outside_a_guarded_block():
    for block in BLOCKS:
        if any(word in block for word in ("docker start", "docker create", " create\n", "--execute", "docker run", "network connect")):
            assert "quarantine_apply.py status ||" in block, block


def test_a_missing_or_changed_network_stops_before_anything_else(tmp_path):
    block = next(b for b in BLOCKS if "facts=" in b)
    code, ran = _run(tmp_path, block, quarantine_ok=True)
    assert code == 0 and "quarantine_apply.py status" in ran
    for name in FACTS:
        for broken in ({k: v for k, v in FACTS.items() if k != name}, {**FACTS, name: FACTS[name].replace("icc=false", "icc=true")}):
            code, ran = _run(tmp_path, block, quarantine_ok=True, facts=broken)
            assert code != 0 and "quarantine_apply.py" not in ran, (name, ran)
    assert CODE.index("git clone") < CODE.index("quarantine_apply.py status")
    assert "cannot proceed until" in DOC and "not an atomic" in DOC
