"""The operator sheet's Part C is one ordered procedure, and its stop conditions stay in it."""
from __future__ import annotations

import pathlib
import re
import subprocess

ROOT = pathlib.Path(__file__).resolve().parents[2]
SHEET = (ROOT / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
PART_C = SHEET[SHEET.index("## Part C"):SHEET.index("## Part D")]
STEPS = dict(re.findall(r"(?ms)^\*\*(C\d+) — (.*?)(?=^\*\*C\d+ — |^---)", PART_C))


def test_the_steps_are_numbered_in_the_order_they_are_run():
    assert [int(n[1:]) for n in STEPS] == list(range(1, 16))
    for step, needle in (("C3", "quarantine_apply.py install"), ("C4", "gateway_settings_check.py"), ("C5", "--profile paper-handover create"),
                         ("C6", "only the holder"), ("C7", "restore checks"), ("C8", "prod-private-combined.yml"),
                         ("C9", "ibkr_compatibility_install.py"), ("C10", "ibkr_compatibility_release_receipt.py"),
                         ("C11", "quarantine_apply.py release"), ("C12", "--execute --confirm <first 12 of the gateway id>"),
                         ("C13", "authoritative"), ("C14", "cutover_gate.py"), ("C15", "DNS")):
        assert needle in STEPS[step], (step, needle)
    first = lambda needle: next(n for n, body in STEPS.items() if needle in body)
    assert first("--profile paper-handover create") == "C5" and first("quarantine_apply.py release") == "C11"
    c12 = STEPS["C12"]
    order = ["gateway_settings_check.py", "--draft-start-approval", "gateway_startup_gate.py gate", "--draft-activation", "--execute --confirm"]
    assert [c12.index(x) for x in order] == sorted(c12.index(x) for x in order)


def test_the_create_block_is_guarded_and_nothing_else_creates_or_starts_the_gateway():
    blocks = re.findall(r"```bash\n(.*?)```", PART_C, re.S)
    assert len(blocks) == 1
    block = blocks[0]
    assert subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True).returncode == 0
    create = block.index("paper-handover create")
    for guard in ("set -euo pipefail", "holder_precheck.py check ||", 'test -z "$existing"', "OPS4_START_UNLOCKED=yes"):
        assert block.index(guard) < create, guard
    for banned in ("docker start", "compose up", "compose start", "compose run", "sysctl", "docker rm"):
        assert banned not in block


def test_the_stop_conditions_and_approvals_are_still_there_and_nothing_stale_is():
    flat = " ".join(PART_C.split())
    for phrase in ("any unexpected result is a stop", "not** a reason to change a host-wide sysctl", "Do not widen the allowlist",
                   "owned by uid 1000", "separate owner approval", "does not intercept Docker", "do not redeploy or restart it",
                   "Only `verified_quarantined` is success", "Only `released_verified` is success", "Success is only `started_verified`",
                   "one fingerprint", "Trading activation is a further, separate owner approval"):
        assert phrase in flat, phrase
    for stale in ("blocked pending", "root-owned, mode 0400/0600, in a root-owned", "not yet a tool", "**not written**", "If the facts verdict is `BLOCKED`"):
        assert stale not in flat, stale


def test_the_backend_step_names_the_commissioning_gate_and_what_to_check():
    c8 = " ".join(STEPS["C8"].split())
    for phrase in ("COMPOSE_PROFILES=commission", "PROD_COMMISSION_APPROVED=yes", "owner's separate approval", "Raw Compose",
                   "auto deploy and previews all off", "exactly `db`, `backend` and `frontend`", "olbostrade_contabo_prod_pgdata",
                   "backend healthy", "Coolify did not apply the profile: stop", "both write flags read `false`"):
        assert phrase in c8, phrase
    combined = (ROOT / "docker-compose.coolify.prod-private-combined.yml").read_text()
    assert "profiles: [commission]" in combined and "${PROD_COMMISSION_APPROVED:-no}" in combined       # why the gate must be named


def test_a_failed_login_never_defaults_to_restarting_the_old_database():
    c12 = " ".join(STEPS["C12"].split())
    assert "Rollback A applies" not in c12
    for phrase in ("A only with positive proof", "no DNS change", "otherwise, including when unsure", "never restart Hetzner's stale database"):
        assert phrase in c12, phrase
    part_d = " ".join(SHEET[SHEET.index("## Part D"):].split())
    assert "Rollback A — only with positive proof of no Contabo data write" in part_d and "do **not** restart Hetzner's stale database" in part_d


def test_the_sheets_queries_use_columns_that_exist():
    """The freeze scripts asked for position_claims.status; the column is `state`, so the check failed on the live database."""
    from app.models.execution_event import ExecutionEvent
    from app.models.position_claim import UNRESOLVED_STATES, PositionClaim

    text = pathlib.Path(__file__).resolve().parents[2].joinpath("deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
    claims = re.findall(r"from position_claims where (\w+) in \(([^)]*)\)", text)
    assert len(claims) == 2                                                      # A3b and A4
    for column, states in claims:
        assert column in PositionClaim.__table__.columns
        assert {s.strip("' ") for s in states.split(",")} == set(UNRESOLVED_STATES)
    column, by = re.search(r"select (\w+) from execution_events where kind='mode_change' order by (\w+) desc", text).groups()
    assert {column, by, "kind"} <= set(ExecutionEvent.__table__.columns.keys())
