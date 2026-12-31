"""The diagnostics against a real PostgreSQL: which duplicate is kept, that the piped command works, and that the database refuses a write.

A mocked session would accept any SQL and any transaction mode, which are exactly the two things under test.
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
import pytest_asyncio
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.models.signal_outcome import SignalOutcome

TEST_DB_URL = os.getenv("OLBOS_TEST_DATABASE_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not TEST_DB_URL, reason="needs a real PostgreSQL; set OLBOS_TEST_DATABASE_URL")]

BACKEND = pathlib.Path(__file__).parents[1]
SCRIPT = BACKEND / "scripts/signal_skill_report.py"
spec = importlib.util.spec_from_file_location("signal_skill_report", SCRIPT)
skill = importlib.util.module_from_spec(spec)
spec.loader.exec_module(skill)

FIRST = date(2026, 1, 5)
DAYS = [d for d in (FIRST + timedelta(days=i) for i in range(120)) if d.weekday() < 5]

#: Started with the interpreter, so the script is still read from standard input exactly as an operator pipes it.
FAKE_SPY = """
import app.services.spy_scorecard as sc
from datetime import date, timedelta
async def fetch_spy(_now):
    days = (date(2026, 1, 5) + timedelta(days=i) for i in range(120))
    return {d: 100.0 for d in days if d.weekday() < 5}
sc.fetch_spy = fetch_spy
"""


def _signal(day: date, **over) -> dict:
    made = datetime(day.year, day.month, day.day, 15, tzinfo=timezone.utc)
    return {"id": uuid.uuid4(), "ticker": "A", "asset_type": "equity", "action": "BUY", "confidence": Decimal("0.5"), "entry_price": Decimal("100"),
            "stop_price": Decimal("96"), "target_price": Decimal("108"), "exit_price": Decimal("96"), "status": "stop_hit", "generated_at": made,
            "resolved_at": made + timedelta(days=1 if day.weekday() < 4 else 3), "days_to_resolve": 1, "atr": Decimal("2")} | over


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    async with engine.begin() as c:
        await c.execute(text("DROP TABLE IF EXISTS signal_outcomes CASCADE"))
        await c.run_sync(SignalOutcome.__table__.create)
        rows = [_signal(d) for d in DAYS[:8]]
        # Two at the same instant: the smaller id is kept. It has no usable price, and the valid later one must not take its place.
        rows += [_signal(DAYS[9], id=uuid.UUID(int=1), exit_price=Decimal("NaN"), status="expired"), _signal(DAYS[9], id=uuid.UUID(int=2))]
        # Repeats later that day, an opposite direction the same day, and another kind of asset.
        rows += [_signal(DAYS[0], generated_at=datetime(2026, 1, 5, 15 + n, tzinfo=timezone.utc), exit_price=Decimal("150")) for n in (1, 2, 8)]
        rows += [_signal(DAYS[0], action="SELL", stop_price=Decimal("104"), target_price=Decimal("92"), exit_price=Decimal("104")), _signal(DAYS[0], asset_type="crypto", ticker="BTC")]
        await c.execute(insert(SignalOutcome), rows)
    yield async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as c:
        await c.execute(text("DROP TABLE IF EXISTS signal_outcomes CASCADE"))
    await engine.dispose()


async def _fingerprint(sessions) -> str:
    async with sessions() as s:
        return (await s.execute(text("SELECT md5(string_agg(t::text, '' ORDER BY id)) FROM signal_outcomes t"))).scalar()


def _pipe(tmp_path, *argv) -> subprocess.CompletedProcess:
    (tmp_path / "sitecustomize.py").write_text(FAKE_SPY)
    env = os.environ | {"DATABASE_URL": TEST_DB_URL, "PYTHONPATH": f"{BACKEND}{os.pathsep}{tmp_path}"}
    return subprocess.run([sys.executable, "-", *argv], input=SCRIPT.read_text(), capture_output=True, text=True, cwd=BACKEND, env=env, timeout=120)


async def test_the_piped_command_keeps_the_first_signal_and_changes_nothing(db, tmp_path):
    before = await _fingerprint(db)
    done = _pipe(tmp_path, "--diagnostics", "--format", "json")
    assert done.returncode == 0, done.stderr
    d = json.loads(done.stdout)
    c = d["coverage"]
    assert (c["recorded"], c["unique"], c["duplicates_excluded"], c["usable"]) == (14, 10, 4, 9)
    assert c["excluded"] == {"exit price is not a number": 1}
    # The +50% repeat of the first day is not used: every BUY kept is a 4% loss before costs.
    buys = next(g for g in d["partitions"]["tables"]["direction"] if g["group"] == "BUY")
    assert buys["return"] == pytest.approx(-0.041) and d["partitions"]["reconciliation"]["ok"]
    plain = _pipe(tmp_path)
    assert plain.returncode == 0 and plain.stdout.splitlines() == d["baseline"]["report"]
    assert _pipe(tmp_path, "--diagnostics").stdout.startswith(plain.stdout.rstrip("\n"))
    assert await _fingerprint(db) == before


@pytest.mark.parametrize("argv", [["--diagnostics"], []])
async def test_the_database_itself_refuses_a_write(db, monkeypatch, capsys, argv):
    import app.core.database as database
    before = await _fingerprint(db)
    monkeypatch.setattr(database, "AsyncSessionLocal", db)
    monkeypatch.setattr(skill, "DIAGNOSTIC_SQL" if argv else "SQL", "UPDATE signal_outcomes SET confidence = 0 RETURNING *")
    if argv:
        assert await skill.main(argv) == 1
        shown = capsys.readouterr()
        assert shown.out == "" and "diagnostics failed" in shown.err
    else:
        with pytest.raises(Exception, match="read-only transaction"):
            await skill.main(argv)
    assert await _fingerprint(db) == before
