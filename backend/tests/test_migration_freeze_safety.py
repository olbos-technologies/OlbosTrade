"""Migration freeze safety: the freeze must never cancel a protective stop or flatten a position.

Background (2026-12-19). The migration documents said "engage the kill switch" to freeze
the system. Engaging the kill switch cancels EVERY open order, protective stops included,
and flattens all positions with market orders (over a weekend they queue for the open).
The correct freeze is Manual execution mode, which sends no orders and touches none.

What this file pins, so a later change has to be a deliberate one:
  1. Manual mode really does suppress automated entries (the dispatch path returns early,
     and every caller of `_execute_signal` is a known, human-initiated route or autopilot).
  2. Setting the mode touches no broker and no kill switch, and a failed write is safe.
  3. The kill switch can only be engaged from three human-operated routes.
  4. Which background code can cancel orders (the orphan sweep and the reconciliation
     canceller) is recorded, as is the fact that the read-only broker does NOT block
     cancels. Contabo's backend must not run those jobs before activation approval.
  5. The migration documents never tell an operator to use the kill switch.

IMPORTANT — what these tests are. The AST tests are **source-level characterisation**: they read the
code and, for the unsafe behaviours (the orphan sweep running with `dry_run=False` and no mode gate,
`ReadOnlyBroker` blocking only two methods), they pin what the code does TODAY so that a change is
noticed. They are not runtime verification and do not show in-flight safety (an entry already past the
Manual-mode check continues; `execution_interlock` looks only at the kill switch). Requirement R1
(`deploy/contabo/R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md`) replaces the pins with behavioural no-write
tests against a recording fake broker. The document and operator-sheet tests at the end guard the
procedure itself: no kill-switch instruction, no conflicting legacy phase, the safe ordering of
steps, fail-closed scripts, and no raw broker records.

Source-level checks (AST) are used where importing the application would need the whole
dependency stack; a scan that matched nothing would prove nothing, so each asserts that it
found what it expected to read.
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[2]
APP = REPO / "backend" / "app"


def _tree(rel: str) -> ast.Module:
    path = APP / rel
    assert path.exists(), path
    return ast.parse(path.read_text())


def _callers(name: str) -> dict[str, list[str]]:
    """{file: sorted enclosing function names} for every call to `name` under app/."""
    found: dict[str, set[str]] = {}
    for path in APP.rglob("*.py"):
        stack: list[str] = []

        class V(ast.NodeVisitor):
            def visit_FunctionDef(self, node):
                stack.append(node.name); self.generic_visit(node); stack.pop()
            visit_AsyncFunctionDef = visit_FunctionDef

            def visit_Call(self, node):
                f = node.func
                called = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None
                if called == name:
                    found.setdefault(str(path.relative_to(APP)), set()).add(stack[-1] if stack else "<module>")
                self.generic_visit(node)

        V().visit(ast.parse(path.read_text()))
    return {k: sorted(v) for k, v in sorted(found.items())}


# ── 1. Manual mode suppresses automated entries ─────────────────────────────

def test_manual_mode_returns_before_any_order_or_queue_work():
    tree = _tree("api/routes/trade_desk.py")
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle_signal")
    manual = next(
        n for n in ast.walk(fn)
        if isinstance(n, ast.If) and "ExecutionMode.MANUAL" in ast.unparse(n.test)
    )
    assert all(isinstance(stmt, ast.Return) and stmt.value is None for stmt in manual.body), \
        "the MANUAL branch of handle_signal must do nothing but return"


def test_execute_signal_is_only_reached_from_known_routes_and_autopilot():
    """A new caller means a new way to place an entry; it must be reviewed against Manual mode."""
    callers = _callers("_execute_signal")
    assert callers == {"api/routes/trade_desk.py": ["approve_rotation_review", "approve_signal",
                                                    "handle_signal", "manual_trade"]}


def test_scan_entries_are_dispatched_through_the_mode_gate():
    """Every scan in main.py hands entries to dispatch_entry, which runs handle_signal."""
    callers = _callers("dispatch_entry")
    assert "main.py" in callers and callers["main.py"], "no dispatch_entry callers found in main.py"
    assert _callers("handle_signal").get("services/entry_dispatch.py"), "dispatch_entry no longer calls handle_signal"


# ── 2. Setting the mode touches no broker and no kill switch ─────────────────

def test_the_execution_mode_module_cannot_reach_the_broker_or_kill_switch():
    tree = _tree("services/execution_mode.py")
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported, "read no imports"
    for module in imported:
        assert "kill_switch" not in module and "broker" not in module, module
    source = (APP / "services/execution_mode.py").read_text()
    for forbidden in ("engage(", "cancel_order", "flatten", "place_order", "get_broker"):
        assert forbidden not in source, forbidden


def _manager():
    from app.services.execution_mode import ExecutionMode, ExecutionModeManager
    return ExecutionModeManager(), ExecutionMode


def test_setting_manual_is_recorded_and_changes_nothing_else():
    mgr, Mode = _manager()
    recorded = []

    async def record(mode, by, at):
        recorded.append(mode.value)
    mgr._record = record
    asyncio.run(mgr.set_mode(Mode.AUTOPILOT))
    result = asyncio.run(mgr.set_mode(Mode.MANUAL))
    assert mgr.mode == Mode.MANUAL
    assert result["persistence"] == "confirmed"      # the operator sheet requires exactly this
    assert recorded == ["autopilot", "manual"]


def test_a_failed_write_never_leaves_automation_running_after_a_freeze():
    mgr, Mode = _manager()
    ok = {"write": True}

    async def record(mode, by, at):
        if not ok["write"]:
            raise RuntimeError("database down")
    mgr._record = record
    asyncio.run(mgr.set_mode(Mode.AUTOPILOT))

    ok["write"] = False
    async def freeze():
        try:
            return await mgr.set_mode(Mode.MANUAL)
        finally:
            mgr._cancel_retry()                       # do not leave the background retry running
    result = asyncio.run(freeze())
    assert mgr.mode == Mode.MANUAL                    # in force immediately, even without a durable row
    assert result["persistence"] == "unconfirmed"     # and the operator is told it is not durable


def test_raising_the_mode_is_refused_when_it_cannot_be_recorded():
    mgr, Mode = _manager()

    async def record(mode, by, at):
        raise RuntimeError("database down")
    mgr._record = record
    result = asyncio.run(mgr.set_mode(Mode.AUTOPILOT))
    assert mgr.mode == Mode.MANUAL and result["persistence"] == "unavailable"


# ── 3. The kill switch is only engaged by human-operated routes ──────────────

def test_the_kill_switch_is_never_engaged_automatically():
    assert _callers("engage") == {
        "api/routes/risk.py": ["engage_kill_switch_ui", "trigger_kill_switch"],
        "api/routes/trade_desk.py": ["set_kill_switch"],
    }


# ── 4. What can still cancel orders in Manual mode (documented, pinned) ──────

def test_the_orphan_sweep_is_the_only_scheduled_canceller_and_is_not_mode_gated():
    assert _callers("sweep_orphaned_orders") == {"main.py": ["_sweep_orphaned_orders"]}
    wrapper = next(n for n in ast.walk(_tree("main.py"))
                   if isinstance(n, ast.AsyncFunctionDef) and n.name == "_sweep_orphaned_orders")
    text = ast.unparse(wrapper)
    # Recorded as a fact, not endorsed: nothing here consults the execution mode, the kill
    # switch or EXECUTION_ENABLED. Contabo must gate it before the backend meets a broker.
    assert "execution_mode" not in text and "is_engaged" not in text and "execution_enabled" not in text
    assert "dry_run=False" in text


def test_the_read_only_broker_blocks_placing_but_not_cancelling():
    tree = _tree("broker/read_only_broker.py")
    blocked = next(ast.literal_eval(n.value) for n in ast.walk(tree)
                   if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "_BLOCKED_METHODS" for t in n.targets))
    assert tuple(blocked) == ("place_order", "place_equity_order")


def test_stop_backfill_submits_no_orders():
    source = (APP / "services/stop_backfill.py").read_text()
    for call in ("place_order", "place_equity_order", "cancel_order", "modify"):
        assert call + "(" not in source, call


# ── 5. The migration documents never tell the operator to use the kill switch ─

MIGRATION_DOCS = [
    "docs/MIGRATE_HETZNER_TO_CONTABO.md",
    "deploy/contabo/CUTOVER_PLAN_2026-12-19.md",
    "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md",
    "deploy/contabo/MIGRATION_WORKPLAN_2026-12-19.md",
    "deploy/contabo/GATEWAY_READINESS_2026-12-19.md",
    "deploy/contabo/HANDOFF_CODEX_2026-12-19.md",
    "deploy/contabo/FREEZE_SAFETY_VERIFICATION_2026-12-19.md",
    "deploy/contabo/R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md",
]
_NEGATION = re.compile(r"\b(never|not|no|must not|isn't|without|wrong|cancels?|flatten\w*)\b", re.I)


@pytest.mark.parametrize("rel", MIGRATION_DOCS)
def test_migration_docs_only_mention_the_kill_switch_to_forbid_it(rel):
    lines = (REPO / rel).read_text().splitlines()
    mentions = [i for i, line in enumerate(lines) if re.search(r"kill[- ]?switch", line, re.I)]
    for i in mentions:
        if 'call("GET"' in lines[i]:
            continue            # the read-only status check in the operator sheet's record step
        window = " ".join(lines[max(0, i - 3): i + 4])
        assert _NEGATION.search(window), f"{rel}:{i + 1} mentions the kill switch without forbidding it: {lines[i]!r}"
        # an unquoted imperative ("engage the kill switch") is an instruction, whatever follows it
        unquoted = re.sub(r'"[^"]*"|`[^`]*`', "", lines[i])
        if re.search(r"\b(engage|press|trigger|use|enable)\s+(the\s+)?kill[- ]?switch", unquoted, re.I):
            assert re.search(r"\b(never|not|must not|wrong)\b", " ".join(lines[max(0, i - 1): i + 1]), re.I), \
                f"{rel}:{i + 1} instructs the kill switch: {lines[i]!r}"


def test_the_docs_scan_actually_read_something():
    total = sum(len(re.findall(r"kill[- ]?switch", (REPO / rel).read_text(), re.I)) for rel in MIGRATION_DOCS)
    assert total >= 8


def test_the_operator_sheet_freezes_with_manual_mode_and_requires_confirmed_persistence():
    sheet = (REPO / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md").read_text()
    assert '"/api/trade-desk/execution-mode", {"mode": "manual"}' in sheet
    assert "confirmed" in sheet and "persistence" in sheet
    for forbidden in ("/kill-switch/engage", "/kill-switch/trigger", 'POST", "/api/trade-desk/kill-switch"'):
        assert forbidden not in sheet
    # the only kill-switch endpoint it may call is the read-only status check
    assert 'call("GET",  "/api/trade-desk/kill-switch")' in sheet


# ── 6. The procedure itself: no conflicting legacy phase, safe ordering, fail-closed scripts ──

SHEET = REPO / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md"
LEGACY = REPO / "docs/MIGRATE_HETZNER_TO_CONTABO.md"


def _fences(text: str) -> list[str]:
    blocks = re.findall(r"```(?:bash|sh)?\n(.*?)```", text, re.S)
    assert blocks, "found no code blocks"
    return blocks


def test_the_legacy_runbook_is_marked_non_authoritative_and_holds_no_conflicting_commands():
    text = LEGACY.read_text()
    head = text[:1800]
    assert "STATUS OF THIS DOCUMENT" in head and "not authoritative" in head
    assert "operator sheet wins" in head
    commands = "\n".join(_fences(text))
    # the watchdog must never be installed, and the Hetzner-style starts must not be runnable commands
    assert not re.search(r"^\s*bash\s+\S*install_ibkr_watchdog\.sh", commands, re.M)
    assert not re.search(r"^\s*bash\s+\S*deploy/hetzner/up\.sh", commands, re.M)


def test_every_rollback_section_stops_and_verifies_contabo_before_starting_hetzner():
    text = LEGACY.read_text()
    sections = re.findall(r"(?ms)^## Rollback\n(.*?)(?=^## |\Z)", text)
    assert len(sections) == 2, "expected the generic and the amended-handover rollback sections"
    for body in sections:
        stop = re.search(r"stop[^\n]{0,60}Contabo|Contabo[^\n]{0,40}stop", body, re.I)
        start = re.search(r"(start|restart)[^\n]{0,60}Hetzner|Hetzner[^\n]{0,60}(start|restart)", body, re.I)
        assert stop and start and stop.start() < start.start(), body[:300]


def test_the_operator_sheet_calls_manual_mode_a_soft_freeze_and_makes_r1_a_precondition():
    sheet = SHEET.read_text()
    assert "soft freeze, not a quiescence barrier" in sheet
    assert "R1" in sheet and "before any Contabo backend is given" in sheet
    assert "hard stop" in sheet and "do not try to cancel" in sheet


def test_the_operator_sheet_blocks_order_actions_and_checks_quiescence_before_the_backend_stops():
    sheet = SHEET.read_text()
    order = [sheet.index(x) for x in ("A3. Soft freeze", "stop frontend", "position_claims", "stop backend", "Owner takes **S1**")]
    assert order == sorted(order), order


def test_the_operator_sheet_removes_every_restart_path_before_stopping_the_gateway():
    sheet = SHEET.read_text()
    a5 = sheet[sheet.index("**A5."):sheet.index("**A6.")]
    restart_no = a5.index("docker update --restart=no ibkr-gateway")
    cron = a5.index("#CUTOVER#")
    watchdog_check = a5.index("pgrep -af ibkr_watchdog")
    stop = a5.index("docker stop ibkr-gateway")
    assert restart_no < cron < watchdog_check < stop
    assert "prior-restart-policy.txt" in sheet          # the prior policy is captured before it is changed


def test_rollback_keeps_automation_suppressed_until_a_fresh_login_is_asserted():
    sheet = SHEET.read_text()
    rb = sheet[sheet.index("**Rollback A"):sheet.index("**Rollback B")]
    start = rb.index("docker start ibkr-gateway")
    fresh = rb.index("docker logs --since")
    restore_policy = rb.index('docker update --restart="$(cat')
    restore_cron = rb.index("crontab /root/cutover/crontab.before")
    contabo_first = rb.index("Contabo first")
    assert contabo_first < start < fresh < restore_policy and fresh < restore_cron
    assert "grep -q 'Login has completed'" in rb and ":0FA2" in rb         # asserts a login and a listener
    assert "historical" in rb or "older success" in rb                      # and forbids trusting old log lines


def test_the_scripts_fail_closed_and_move_exact_evidence_files():
    sheet = SHEET.read_text()
    assert sheet.count("set -euo pipefail") >= 3
    assert '"$DUMP.partial"' in sheet and 'mv "$DUMP.partial" "$DUMP"' in sheet   # no half-written dump keeps its name
    assert "MANIFEST.sha256" in sheet and "sha256sum -c" in sheet
    assert "olbostrade-cutover-*" not in sheet and "*.dump" not in sheet            # exact names, no wildcard
    for transferred in ("rowcounts-source.txt", "alembic-source.txt", "stamp.env", "dbsize-source.txt"):
        assert transferred in sheet.split("**A7.")[1]
    restore = sheet[sheet.index("## Part B"):sheet.index("## Part C")]
    for assertion in ("olbostrade_contabo_prod_pgdata", "@sha256:32d89e53", ".Internal", "PortBindings", "= 0 "):
        assert assertion in restore, assertion
    assert "umask 077" in sheet and "install -d -m 700" in sheet                  # restricted evidence directory


def test_the_operator_sheet_never_prints_or_saves_raw_broker_records():
    sheet = SHEET.read_text()
    assert "a2-open-orders.json" not in sheet
    a2 = sheet[sheet.index("**A2."):sheet.index("**A3.")]
    assert "print(d)" not in a2 and 'd.get("orders")' not in a2 and 'print(d.get("orders' not in a2
    assert 'for k in ("available"' in a2                                        # a whitelisted projection only
    assert "never printed or saved" in a2


def test_the_r1_specification_lists_the_acceptance_tests_and_a_default_off_setting():
    spec = (REPO / "deploy/contabo/R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md").read_text()
    for marker in ("P0", "T1", "T2", "T3", "T4", "T5", "T6", "T7", "default **off**", "recording fake", "every caller"):
        assert marker in spec, marker
    assert "not implemented" in spec.lower()
