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

def test_the_orphan_sweep_is_the_only_scheduled_canceller_and_is_gated_only_by_the_broker_write_setting():
    assert _callers("sweep_orphaned_orders") == {"main.py": ["_sweep_orphaned_orders"]}
    wrapper = next(n for n in ast.walk(_tree("main.py"))
                   if isinstance(n, ast.AsyncFunctionDef) and n.name == "_sweep_orphaned_orders")
    text = ast.unparse(wrapper)
    # R1 closed the gap for deployments that cannot write: the job is skipped when BROKER_WRITES_ENABLED is off
    # (test_broker_write_gating.py proves it at runtime). On a deployment that CAN write it is still not mode-gated,
    # which is Hetzner's existing behaviour and is deliberately unchanged.
    assert "skip_if_writes_off" in text
    assert "execution_mode" not in text and "is_engaged" not in text and "execution_enabled" not in text
    assert "dry_run=False" in text


def test_the_read_only_broker_wrapper_still_blocks_only_placing_cancels_are_guarded_below_it():
    # The wrapper is unchanged (EXECUTION_ENABLED=false semantics are not touched). Cancels, modifications and
    # flattening are refused by the R1 choke point beneath it, which no wrapper can be bypassed to avoid.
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


# ── 6. The procedure itself ──────────────────────────────────────────────────
# The operator sheet's scripts are extracted from the document and RUN against stub commands, so the
# ordering, the hard stops and the fail-closed behaviour are exercised, not just described.

import json
import os
import subprocess
import sys
import textwrap

SHEET = REPO / "deploy/contabo/CUTOVER_OPERATOR_SHEET_2026-12-19.md"
LEGACY = REPO / "docs/MIGRATE_HETZNER_TO_CONTABO.md"
_SCRIPT = re.compile(r"```bash\n# FILE: (?P<name>[\w.-]+)\n(?P<body>.*?)```", re.S)


def _scripts() -> dict[str, str]:
    found = {m["name"]: m["body"] for m in _SCRIPT.finditer(SHEET.read_text())}
    assert len(found) >= 15, f"expected the sheet's scripts, found {sorted(found)}"
    return found


def _fences(text: str) -> list[str]:
    blocks = re.findall(r"```(?:bash|sh)?\n(.*?)```", text, re.S)
    assert blocks, "found no code blocks"
    return blocks


def test_the_legacy_runbook_is_marked_non_authoritative_and_holds_no_conflicting_commands():
    text = LEGACY.read_text()
    head = text[:1800]
    assert "STATUS OF THIS DOCUMENT" in head and "not authoritative" in head and "operator sheet wins" in head
    commands = "\n".join(_fences(text))
    assert not re.search(r"^\s*bash\s+\S*install_ibkr_watchdog\.sh", commands, re.M)
    assert not re.search(r"^\s*bash\s+\S*deploy/hetzner/up\.sh", commands, re.M)


def test_every_rollback_section_stops_and_verifies_contabo_before_starting_hetzner():
    sections = re.findall(r"(?ms)^## Rollback\n(.*?)(?=^## |\Z)", LEGACY.read_text())
    assert len(sections) == 2
    for body in sections:
        stop = re.search(r"stop[^\n]{0,60}Contabo|Contabo[^\n]{0,40}stop", body, re.I)
        start = re.search(r"(start|restart)[^\n]{0,60}Hetzner|Hetzner[^\n]{0,60}(start|restart)", body, re.I)
        assert stop and start and stop.start() < start.start(), body[:300]


def test_the_sheet_states_its_rules_and_decisions():
    sheet = SHEET.read_text()
    assert "soft freeze, not a quiescence barrier" in sheet
    assert "before any Contabo backend is given" in sheet and "R1" in sheet
    assert "hard stop" in sheet.lower() and "do not try to cancel" in sheet
    assert "Decisions that must be explicit" in sheet and "Server trust" in sheet and "Credentials on the Contabo host" in sheet
    assert "Preflight" in sheet and "attests" in sheet           # the owner attests no one else calls the API


def test_all_four_snapshots_are_mandatory_and_the_baseline_is_fresh():
    sheet = SHEET.read_text()
    table = sheet[sheet.index("## The four broker-side snapshots"):sheet.index("## Preflight")]
    for name in ("S0", "S1", "S2", "S3"):
        assert f"**{name}**" in table, name
    assert "optional" not in table.lower() and "all mandatory" in table
    assert "immediately before A3" in table and "stale" in table
    for column in ("symbol", "action", "order_type", "quantity", "stop_price", "status"):
        assert column in table
    assert "no ids and no account" in table.lower()
    assert "Optionally take S2" not in sheet


def test_scripts_start_fail_closed_and_never_mask_failures():
    for name, body in _scripts().items():
        assert body.lstrip().startswith("set -euo pipefail"), name
        assert not re.search(r"\|\|\s*echo", body), f"{name}: `|| echo` masks a failure"
        assert not re.search(r"\|\s*grep\s+-\w*q", body), f"{name}: `| grep -q` can SIGPIPE under pipefail; use a here-string"
        assert not re.search(r"^\s*(source|\.)\s+\S", body, re.M), f"{name}: sources a file"
        assert "stamp.env" not in body, name
    for rest in re.findall(r"```bash\n(?!# FILE:)(.*?)```", SHEET.read_text(), re.S):
        assert "| tee" not in rest                         # nothing unscripted pipes into tee


def test_every_block_is_syntactically_valid_bash():
    for block in _fences(SHEET.read_text()):
        result = subprocess.run(["bash", "-n"], input=block, text=True, capture_output=True)
        assert result.returncode == 0, result.stderr


def test_the_sheet_never_prints_or_saves_raw_broker_records():
    scripts = _scripts()
    assert "a2-open-orders.json" not in SHEET.read_text()
    snap = scripts["a2-snapshot.sh"]
    assert "print(d)" not in snap and "print(d.get(\"orders" not in snap
    assert '"order_id"' not in snap and '"account"' not in snap and "perm_id" not in snap     # no identifiers in the projection
    assert "not printed" in snap
    assert "(d)" not in scripts["d3-start-app.sh"] and ", d)" not in scripts["d3-start-app.sh"]


def test_the_freeze_script_uses_manual_mode_and_requires_confirmed_persistence():
    freeze = _scripts()["a3-freeze.sh"]
    assert '"/api/trade-desk/execution-mode", {"mode": "manual"}' in freeze
    assert 'r.get("persistence") == "confirmed"' in freeze
    for forbidden in ("/kill-switch/engage", "/kill-switch/trigger", 'call("POST", "/api/trade-desk/kill-switch"'):
        assert forbidden not in SHEET.read_text()


def test_the_r1_specification_covers_the_review_points():
    spec = (REPO / "deploy/contabo/R1_BROKER_MUTATION_SAFEGUARDS_2026-12-19.md").read_text()
    for marker in ("P0", "T1", "T2", "T3", "T4", "T5", "T6", "T7", "recording fake", "every caller", "not implemented"):
        assert marker in spec.lower() or marker in spec, marker
    for marker in ("Missing,\n   empty or malformed means off", "Hetzner must carry an explicit, separately reviewed setting",
                   "not** a global unconditional\n     enable", "no Hetzner\n     deployment is authorised",
                   "sees it from inside the container", "fails startup", "per-tenant", "alternate constructor", "HTTP **transport**",
                   "raw client"):
        assert marker in spec, marker


# -- running the extracted scripts against stubs ------------------------------------------------

def _bin(tmp_path, **stubs):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    for name, body in stubs.items():
        path = bindir / name
        path.write_text("#!/usr/bin/env bash\n" + textwrap.dedent(body))
        path.chmod(0o755)
    return bindir


def _run(tmp_path, name, *args, env=None, bindir=None):
    script = tmp_path / name
    script.write_text(_scripts()[name])
    full = {**os.environ, "CUTOVER_WORK": str(tmp_path / "work"), "STUB_DIR": str(tmp_path), **(env or {})}
    if bindir:
        full["PATH"] = f"{bindir}:{full['PATH']}"
    (tmp_path / "work").mkdir(exist_ok=True)
    return subprocess.run(["bash", str(script), *args], env=full, capture_output=True, text=True, timeout=60, cwd=tmp_path)


def _calls(tmp_path):
    log = tmp_path / "calls.log"
    return log.read_text().splitlines() if log.exists() else []


def _a5_stubs(tmp_path, cron_writable=True):
    return _bin(
        tmp_path,
        docker="""
            echo "docker $*" >> "$STUB_DIR/calls.log"
            state="$STUB_DIR/state"; [ -f "$state" ] || printf 'running=true restart=unless-stopped' > "$state"
            case "$*" in
              "update --restart=no ibkr-gateway") sed -i 's/restart=[a-z-]*/restart=no/' "$state" ;;
              "stop ibkr-gateway") sed -i 's/running=[a-z]*/running=false/' "$state" ;;
              *State.Running*) cat "$state" ;;
              *RestartPolicy.Name*) sed 's/.*restart=//' "$state" ;;
            esac
        """,
        crontab=("""
            f="$STUB_DIR/cron"
            if [ "$1" = "-l" ]; then cat "$f"; else cat > "$f.new" && mv "$f.new" "$f"; fi   # like real crontab: read all input first
        """ if cron_writable else """
            f="$STUB_DIR/cron"
            if [ "$1" = "-l" ]; then cat "$f"; else cat > /dev/null; fi
        """),
        pgrep='exit "${PGREP_RC:-1}"',
        systemctl="exit 0",
    )


def _a5_ready(tmp_path):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    (work / "prior-restart-policy.txt").write_text("unless-stopped\n")
    (work / "crontab.before").write_text("*/5 * * * * /opt/olbostrade/deploy/hetzner/ibkr_watchdog.sh >> /var/log/w 2>&1\n")
    (tmp_path / "cron").write_text((work / "crontab.before").read_text())


def test_a5_removes_every_restart_path_in_order_before_stopping_the_gateway(tmp_path):
    _a5_ready(tmp_path)
    result = _run(tmp_path, "a5-stop-gateway.sh", bindir=_a5_stubs(tmp_path))
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    update = next(i for i, c in enumerate(calls) if c == "docker update --restart=no ibkr-gateway")
    stop = next(i for i, c in enumerate(calls) if c == "docker stop ibkr-gateway")
    assert update < stop
    assert (tmp_path / "cron").read_text().startswith("#CUTOVER# ")


def test_a5_refuses_to_stop_while_a_watchdog_run_is_in_flight(tmp_path):
    _a5_ready(tmp_path)
    result = _run(tmp_path, "a5-stop-gateway.sh", env={"PGREP_RC": "0"}, bindir=_a5_stubs(tmp_path))
    assert result.returncode != 0 and "watchdog run is in progress" in result.stderr
    assert "docker stop ibkr-gateway" not in _calls(tmp_path)


def test_a5_fails_closed_when_pgrep_itself_errors(tmp_path):
    _a5_ready(tmp_path)
    result = _run(tmp_path, "a5-stop-gateway.sh", env={"PGREP_RC": "2"}, bindir=_a5_stubs(tmp_path))
    assert result.returncode != 0 and "pgrep failed" in result.stderr
    assert "docker stop ibkr-gateway" not in _calls(tmp_path)


def test_a5_refuses_to_stop_if_the_watchdog_cron_could_not_be_disabled(tmp_path):
    _a5_ready(tmp_path)
    result = _run(tmp_path, "a5-stop-gateway.sh", bindir=_a5_stubs(tmp_path, cron_writable=False))
    assert result.returncode != 0 and "watchdog cron still active" in result.stderr
    assert "docker stop ibkr-gateway" not in _calls(tmp_path)


def _manifest(tmp_path, stamp="20261219T220000Z"):
    incoming = tmp_path / "incoming"
    incoming.mkdir(exist_ok=True)
    (incoming / f"olbostrade-cutover-{stamp}.dump").write_bytes(b"PGDMP" + b"x" * 500)
    (incoming / f"TOC-{stamp}.txt").write_text("toc\n" * 150)
    (incoming / f"ROWCOUNTS-{stamp}.txt").write_text("users|3\n")
    (incoming / f"ALEMBIC-{stamp}.txt").write_text("0049\n")
    names = [f"olbostrade-cutover-{stamp}.dump", f"TOC-{stamp}.txt", f"ROWCOUNTS-{stamp}.txt", f"ALEMBIC-{stamp}.txt"]
    out = subprocess.run(["sha256sum", *names], cwd=incoming, capture_output=True, text=True, check=True).stdout
    (incoming / f"MANIFEST-{stamp}.sha256").write_text(out)
    digest = subprocess.run(["sha256sum", f"MANIFEST-{stamp}.sha256"], cwd=incoming, capture_output=True, text=True,
                            check=True).stdout.split()[0]
    return incoming, digest


def _verify(tmp_path, incoming, stamp, digest):
    return _run(tmp_path, "b-verify.sh", stamp, digest,
                env={"INCOMING_DIR": str(incoming), "CUTOVER_DIR": str(tmp_path / "cutover")})


def test_b_verify_accepts_exact_files_and_rejects_every_kind_of_tampering(tmp_path):
    stamp = "20261219T220000Z"
    incoming, digest = _manifest(tmp_path, stamp)
    ok = _verify(tmp_path, incoming, stamp, digest)
    assert ok.returncode == 0 and f"VERIFIED {stamp}" in ok.stdout
    # the destination directory is private
    assert oct((tmp_path / "cutover").stat().st_mode & 0o777) == "0o700"

    assert _verify(tmp_path, incoming, stamp, "0" * 64).returncode != 0            # not the source-held checksum
    assert _verify(tmp_path, incoming, "20261219T22", digest).returncode != 0      # malformed stamp is data, not sourced
    assert _verify(tmp_path, incoming, stamp, "XYZ").returncode != 0

    shutil_tamper = tmp_path / "t2"
    shutil_tamper.mkdir()
    inc2, dig2 = _manifest(shutil_tamper, stamp)
    (inc2 / f"olbostrade-cutover-{stamp}.dump").write_bytes(b"tampered")
    bad = _verify(shutil_tamper, inc2, stamp, dig2)
    assert bad.returncode != 0 and "FAILED" in bad.stdout + bad.stderr

    shutil_missing = tmp_path / "t3"
    shutil_missing.mkdir()
    inc3, dig3 = _manifest(shutil_missing, stamp)
    (inc3 / f"ROWCOUNTS-{stamp}.txt").unlink()
    assert _verify(shutil_missing, inc3, stamp, dig3).returncode != 0


def test_the_restore_script_reverifies_the_manifest_before_it_touches_the_database():
    restore = _scripts()["b-restore.sh"]
    assert restore.index('bash b-verify.sh "$STAMP" "$EXPECTED_MANIFEST_SHA"') < restore.index("pg_restore --exit-on-error")
    assert restore.index("test \"$(p \"select count(*) from information_schema.tables") < restore.index("pg_restore --exit-on-error")
    for assertion in ("olbostrade_contabo_prod_pgdata", "@sha256:32d89e53", ".Internal", "PortBindings", "mode_change"):
        assert assertion in restore, assertion


def test_a_compare_fails_on_any_difference_or_missing_snapshot(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    for name in ("S0", "S2"):
        (work / f"{name}-orders.txt").write_text("AAA SELL STP 10.0 10.0 95.0 None GTC PreSubmitted\n")
        (work / f"{name}-positions.txt").write_text("AAA 10\n")
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode == 0
    (work / "S2-orders.txt").write_text("AAA SELL STP 10.0 10.0 94.0 None GTC PreSubmitted\n")   # a different trigger
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode != 0
    (work / "S2-orders.txt").write_text((work / "S0-orders.txt").read_text())
    (work / "S2-positions.txt").write_text("AAA 9\n")
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode != 0
    (work / "S2-positions.txt").unlink()
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode != 0
    (work / "S2-positions.txt").write_text("AAA 10\n")
    (work / "S0-positions.txt").write_text("")
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode != 0          # an empty baseline is not a baseline


def _a3b_stubs(tmp_path):
    return _bin(
        tmp_path,
        docker="""
            echo "docker $*" >> "$STUB_DIR/calls.log"
            case "$*" in
              compose*) ;;
              *NetworkSettings.Ports*) ports="${PORTS_JSON:-}"; [ -n "$ports" ] || ports='{"8000/tcp":null}'; echo "$ports" ;;
              inspect*Networks*) echo "docker_default " ;;
              network*) echo "${MEMBERS:-olbostrade-backend olbostrade-db ibkr-gateway }" ;;
              logs*) ;;
            esac
        """,
        ss='[ -z "${LISTENERS:-}" ] || echo "$LISTENERS"',
        crontab="echo '*/5 * * * * backup'",
        systemctl="exit 0",
    )


def _a3b(tmp_path, **env):
    (tmp_path / "work").mkdir(exist_ok=True)
    (tmp_path / "work" / "freeze-time.txt").write_text("2026-12-19T22:00:00Z\n")
    (tmp_path / "cron.d").mkdir(exist_ok=True)
    return _run(tmp_path, "a3b-exclude.sh", env={"OLBOS_APP_DIR": str(tmp_path), "CRON_D": str(tmp_path / "cron.d"), **env},
                bindir=_a3b_stubs(tmp_path))


def test_a3b_does_not_mask_a_docker_logs_failure(tmp_path):
    stubs = _a3b_stubs(tmp_path)
    broken = stubs / "docker"
    broken.write_text(broken.read_text().replace("logs*) ;;", "logs*) exit 3 ;;"))
    (tmp_path / "work").mkdir(exist_ok=True)
    (tmp_path / "work" / "freeze-time.txt").write_text("2026-12-19T22:00:00Z\n")
    (tmp_path / "cron.d").mkdir(exist_ok=True)
    result = _run(tmp_path, "a3b-exclude.sh", env={"OLBOS_APP_DIR": str(tmp_path), "CRON_D": str(tmp_path / "cron.d")}, bindir=stubs)
    assert result.returncode != 0


def test_a3b_stops_the_proxy_and_verifies_api_exclusion(tmp_path):
    good = _a3b(tmp_path)
    assert good.returncode == 0, good.stderr
    assert any("stop caddy frontend" in c for c in _calls(tmp_path))
    for label, env, needle in (
        ("a published port", {"PORTS_JSON": '{"8000/tcp":[{"HostIp":"0.0.0.0","HostPort":"8000"}]}'}, "published ports"),
        ("a stranger on the network", {"MEMBERS": "olbostrade-backend olbostrade-db ibkr-gateway some-agent "}, "some-agent"),
        ("a host listener", {"LISTENERS": "LISTEN 0 4096 0.0.0.0:8000"}, "host listener"),
    ):
        other = tmp_path / label.replace(" ", "_")
        other.mkdir()
        result = _a3b(other, **env)
        assert result.returncode != 0 and needle in result.stderr, (label, result.stderr)


def _d2_stubs(tmp_path):
    return _bin(
        tmp_path,
        docker="""
            case "$1" in
              logs) echo "${LOGS:-IBC: Login has completed}" ;;
              inspect) echo 4242 ;;
            esac
        """,
        nsenter="""
            case "$*" in
              *"sport = :4002"*) echo "${LISTEN-LISTEN 0 50 *:4002 *:* users:((\"java\",pid=77,fd=1))}" ;;
              *established*) echo "${EST-0 0 [::ffff:172.18.0.5]:51000 [::ffff:8.17.22.31]:4001 users:((\"java\",pid=77,fd=9))}" ;;
            esac
        """,
    )


def test_d2_requires_a_fresh_login_a_java_owned_listener_and_a_verified_broker_endpoint(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    (work / "rollback-start.txt").write_text("2026-12-19T23:00:00Z\n")
    (work / "expected-broker-ips.txt").write_text("8.17.22.31\n")
    stubs = _d2_stubs(tmp_path)
    ok = _run(tmp_path, "d2-assert-session.sh", bindir=stubs)
    assert ok.returncode == 0 and "FRESH LOGIN, JAVA LISTENER AND IBKR SESSION OK" in ok.stdout, ok.stderr
    owned_by_other = 'LISTEN 0 50 *:4002 *:* users:(("socat",pid=5,fd=3))'
    stranger_ip = '0 0 [::ffff:172.18.0.5]:51000 [::ffff:203.0.113.9]:4001 users:(("java",pid=77,fd=9))'
    not_java = '0 0 [::ffff:172.18.0.5]:51000 [::ffff:8.17.22.31]:4001 users:(("socat",pid=5,fd=9))'
    for label, env in (("no fresh login line", {"LOGS": "IBC: Authenticating..."}),
                       ("port 4002 not owned by java", {"LISTEN": owned_by_other}),
                       ("no listener at all", {"LISTEN": ""}),
                       ("a session to an unverified address", {"EST": stranger_ip}),
                       ("a verified address but not java's connection", {"EST": not_java}),
                       ("no established session", {"EST": ""})):
        result = _run(tmp_path, "d2-assert-session.sh", env=env, bindir=stubs)
        assert result.returncode != 0 and "SESSION OK" not in result.stdout, label
    plain = '0 0 172.18.0.5:51000 8.17.22.31:4001 users:(("java",pid=77,fd=9))'           # a plain IPv4 peer parses too
    assert _run(tmp_path, "d2-assert-session.sh", env={"EST": plain}, bindir=stubs).returncode == 0
    (work / "expected-broker-ips.txt").write_text("8x17x22x31\n")                       # regex look-alike must not match
    look_alike = _run(tmp_path, "d2-assert-session.sh", bindir=stubs)
    assert look_alike.returncode != 0 and "SESSION OK" not in look_alike.stdout
    (work / "expected-broker-ips.txt").write_text("\n8.17.22.31\n")                    # a blank line in the list is harmless
    assert _run(tmp_path, "d2-assert-session.sh", bindir=stubs).returncode == 0
    (work / "expected-broker-ips.txt").unlink()                                    # no owner-verified list: fail closed
    assert _run(tmp_path, "d2-assert-session.sh", bindir=stubs).returncode != 0


def _a6_stubs(tmp_path):
    return _bin(
        tmp_path,
        docker="""
            body="$*"
            case "$body" in
              *pg_dump*) [ "${DUMP_RC:-0}" = 0 ] || exit "$DUMP_RC"; echo PGDMP-data ;;
              *pg_restore*) cat >/dev/null; seq 1 "${TOC_LINES:-200}" ;;
              *alembic_version*) echo 0049 ;;
              *psql*) echo "users|3" ;;
            esac
        """,
    )


def test_a6_never_leaves_a_half_written_dump_and_emits_a_verifiable_manifest(tmp_path):
    stubs = _a6_stubs(tmp_path)
    ok = _run(tmp_path, "a6-dump.sh", bindir=stubs)
    assert ok.returncode == 0, ok.stderr
    stamp = re.search(r"^STAMP=(\S+)$", ok.stdout, re.M)[1]
    manifest_sha = re.search(r"^MANIFEST_SHA256=([0-9a-f]{64})$", ok.stdout, re.M)[1]
    work = tmp_path / "work"
    assert subprocess.run(["sha256sum", "-c", f"MANIFEST-{stamp}.sha256"], cwd=work, capture_output=True).returncode == 0
    assert subprocess.run(["sha256sum", f"MANIFEST-{stamp}.sha256"], cwd=work, capture_output=True, text=True).stdout.split()[0] == manifest_sha

    failed = tmp_path / "failed"
    failed.mkdir()
    bad = _run(failed, "a6-dump.sh", env={"DUMP_RC": "1"}, bindir=_a6_stubs(failed))
    assert bad.returncode != 0
    assert not list((failed / "work").glob("olbostrade-cutover-*.dump"))          # only a .partial may exist

    short = tmp_path / "short"
    short.mkdir()
    assert _run(short, "a6-dump.sh", env={"TOC_LINES": "10"}, bindir=_a6_stubs(short)).returncode != 0


def test_rollback_keeps_automation_suppressed_until_a_fresh_login_is_asserted():
    sheet = SHEET.read_text()
    rb = sheet[sheet.index("**Rollback A"):sheet.index("**Rollback B")]
    contabo_first = rb.index("Contabo first")
    start = rb.index("FILE: d1-start-gateway.sh")
    assertion = rb.index("FILE: d2-assert-session.sh")
    app = rb.index("FILE: d3-start-app.sh")
    restore = rb.index("FILE: d4-restore-automation.sh")
    assert contabo_first < start < assertion < app < restore
    d2 = _scripts()["d2-assert-session.sh"]
    for needle in ("Login has completed", "--since", "sport = :4002", "'java'", "ss -Htnp state established", "dport = :4000",
                   "expected-broker-ips.txt"):
        assert needle in d2, needle
    assert "docker update" not in _scripts()["d1-start-gateway.sh"] and "crontab" not in _scripts()["d1-start-gateway.sh"]


def test_the_quiescence_steps_come_in_the_safe_order():
    sheet = SHEET.read_text()
    order = [sheet.index(x) for x in ("FILE: a3-freeze.sh", "FILE: a3b-exclude.sh", "FILE: a3b-quiesce.sh",
                                      "FILE: a4-stop-backend.sh", "FILE: a5-stop-gateway.sh", "FILE: a6-dump.sh")]
    assert order == sorted(order)
    exclude = _scripts()["a3b-exclude.sh"]
    assert "stop caddy frontend" in exclude and "NetworkSettings.Ports" in exclude and "docker network inspect" in exclude


def _snapshot(tmp_path, payload):
    body = _scripts()["a2-snapshot.sh"]
    code = body[body.index("<<'PY'\n") + len("<<'PY'\n"):body.index("\nPY\n")]
    wrapper = textwrap.dedent("""
        import io, json, os, sys, urllib.request
        os.environ["SECRET_KEY"] = "test"
        payload = json.loads(os.environ["PAYLOAD"])
        urllib.request.urlopen = lambda req, timeout=0: io.StringIO(json.dumps(payload))
        exec(compile(os.environ["CODE"], "snapshot", "exec"))
    """)
    return subprocess.run([sys.executable, "-c", wrapper], capture_output=True, text=True,
                          env={**os.environ, "PAYLOAD": json.dumps(payload), "CODE": code})


def _book(order=None, **book_fields):
    base = {"symbol": "AAA", "action": "SELL", "order_type": "STP", "quantity": 10.0, "remaining": 10.0,
            "stop_price": 95.0, "limit_price": None, "tif": "GTC", "status": "PreSubmitted", "is_protective": True,
            "order_id": 7, "perm_id": 99, "account": "DU0000000"}
    base.update(order or {})
    book = {"available": True, "source": "refreshed", "unprotected_is_reliable": True, "order_count": 1,
            "protective_order_count": 1, "open_position_count": 1, "positions_without_stop": [], "orders": [base]}
    book.update(book_fields)
    return book


def test_the_snapshot_projection_drops_identifiers_and_rejects_anything_doubtful(tmp_path):
    ok = _snapshot(tmp_path, _book())
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.strip() == "AAA SELL STP 10.0 10.0 95.0 None GTC PreSubmitted"
    for secret in ("DU0000000", "99", "order_id", "perm_id", "account"):
        assert secret not in ok.stdout
    assert _snapshot(tmp_path, _book(orders=[], order_count=0, protective_order_count=0, open_position_count=0)).stdout.strip() == "NONE"
    for label, book in (
        ("a missing field", _book(order={"symbol": None})),
        ("a non-resting status", _book(order={"status": "Cancelled"})),
        ("zero remaining", _book(order={"remaining": 0.0})),
        ("an unrecognised type", _book(order={"order_type": "TRAIL"})),
        ("a stop without a trigger", _book(order={"stop_price": None})),
        ("a stale book", _book(source="cache")),
        ("unavailable", _book(available=False)),
        ("a position without a stop", _book(positions_without_stop=[{"ticker": "BBB", "quantity": 5}])),
        ("a working entry", _book(order_count=2)),
        ("open positions and no orders", _book(orders=[], order_count=0, protective_order_count=0)),
    ):
        result = _snapshot(tmp_path, book)
        assert result.returncode != 0 and "HARD STOP" in result.stderr, label


def test_a_compare_never_accepts_an_empty_baseline(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    for name in ("S0", "S2"):
        (work / f"{name}-orders.txt").write_text("")
        (work / f"{name}-positions.txt").write_text("AAA 10\n")
    assert _run(tmp_path, "a-compare.sh", "S0", "S2").returncode != 0


def test_c_isolation_and_a4_treat_every_state_other_than_stopped_as_running(tmp_path):
    stubs = _bin(tmp_path, docker='echo "$STUB_LISTING"')
    for state in ("running", "paused", "restarting", "removing"):
        result = _run(tmp_path, "c-isolation-check.sh", env={"STUB_LISTING": f"ibkr-gateway {state}\nother exited"}, bindir=stubs)
        assert result.returncode != 0, state
    assert _run(tmp_path, "c-isolation-check.sh", env={"STUB_LISTING": "ibkr-gateway exited\nother running"}, bindir=stubs).returncode == 0
    assert _run(tmp_path, "c-isolation-check.sh", env={"STUB_LISTING": ""}, bindir=stubs).returncode != 0   # docker said nothing


def test_the_sheet_records_the_mandatory_preflight_corrections_as_blocking():
    sheet = SHEET.read_text()
    block = sheet[sheet.index("## Mandatory preflight corrections"):sheet.index("## Preflight (the day before")]
    assert "BLOCKING" in block and "must not approve the cutover" in block
    for marker in ("broker position's direction", "option expiry", "opposite", "owner-assisted", "actual stack", "does not displace",
                   "redesign", "R1 behaviour under disabled writes", "expected-broker-ips.txt", "No R1 implementation has been reviewed"):
        assert marker in block or marker.replace("broker position's", "broker position’s") in block, marker
    assert "Mandatory preflight corrections 1 to 7" in sheet


def test_the_rollback_list_matches_by_fixed_string_and_is_not_the_contabo_allowlist():
    d2 = _scripts()["d2-assert-session.sh"]
    assert "grep -Fxq" in d2 and "grep -qx" not in d2                      # fixed-string exact matching, never a regex
    assert '#[}' in d2 or "ip#[" in d2 and "::ffff:" in d2                  # IPv4-mapped peers are normalised first
    block = SHEET.read_text()[SHEET.read_text().index("## Mandatory preflight corrections"):SHEET.read_text().index("## Preflight (the day before")]
    for marker in ("different list", "from the Contabo egress allowlist", "never widens Contabo's egress", "fixed-string",
                   "existing Hetzner gateway session", "Validate the `ss` column and process format", "[::ffff:8.17.22.31]:4001"):
        assert marker in block or marker.replace("`", "") in block, marker
    assert "Mandatory preflight corrections 1 to 7" in SHEET.read_text()


def _target(**over):
    row = {"symbol": "AAA", "action": "SELL", "order_type": "LMT", "quantity": 10.0, "remaining": 10.0, "stop_price": None,
           "limit_price": 120.0, "tif": "GTC", "status": "PreSubmitted", "is_protective": False}
    return {**row, **over}


def test_the_snapshot_accepts_a_take_profit_only_when_it_mirrors_exactly_one_stop():
    def book(*targets, **over):
        stop = _book()["orders"][0]
        return _book(orders=[stop, *targets], order_count=1 + len(targets), **over)
    ok = _snapshot(None, book(_target()))
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout.splitlines() == ["AAA SELL LMT 10.0 10.0 None 120.0 GTC PreSubmitted", "AAA SELL STP 10.0 10.0 95.0 None GTC PreSubmitted"]
    for label, bad in (("an entry", book(_target(action="BUY"))), ("another symbol", book(_target(symbol="BBB"))),
                       ("another size", book(_target(remaining=5.0))), ("two targets", book(_target(), _target())),
                       ("no price", book(_target(limit_price=None))), ("counts disagree", book(_target(), protective_order_count=2))):
        result = _snapshot(None, bad)
        assert result.returncode != 0 and "HARD STOP" in result.stderr, label
