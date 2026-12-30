"""Trades people type into their journal: each owner's own, never near the desk's, against a table made by the real migration."""
from __future__ import annotations

import importlib.util
import os
import uuid
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.api.access as access
import app.api.auth_deps as auth_deps
import app.main as main
from app.core.config import settings

TEST_DB_URL = os.getenv("OLBOS_TEST_DATABASE_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not TEST_DB_URL, reason="needs a real PostgreSQL; set OLBOS_TEST_DATABASE_URL")]
ME, OTHER = uuid.UUID(int=1), uuid.UUID(int=2)
TABLES = ("manual_trades", "journal_entries", "trades", "organizations", "users")
STOCK = {"symbol": "msft", "side": "long", "quantity": "10", "entry_price": "400.50", "opened_on": "2026-12-01"}
CLOSED = {**STOCK, "exit_price": "410.75", "closed_on": "2026-12-10", "fees": "2.5"}


def _migration():
    path = next((Path(__file__).parents[1] / "alembic/versions").glob("0050_*.py"))
    spec = importlib.util.spec_from_file_location("m0050", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migrate(connection, step):
    with Operations.context(MigrationContext.configure(connection)):
        getattr(_migration(), step)()


@pytest_asyncio.fixture
async def db():
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)

    async def drop():
        async with engine.begin() as c:
            for t in TABLES:
                await c.execute(text(f"DROP TABLE IF EXISTS {t} CASCADE"))
    await drop()
    async with engine.begin() as c:
        await c.execute(text("CREATE TABLE users (id uuid PRIMARY KEY, email text, is_active boolean DEFAULT true)"))
        await c.execute(text("CREATE TABLE organizations (id uuid PRIMARY KEY, name text, kind text, personal_for_user_id uuid, created_at timestamptz DEFAULT now())"))
        await c.execute(text("CREATE TABLE trades (id uuid PRIMARY KEY, organization_id uuid)"))
        await c.execute(text("""CREATE TABLE journal_entries (
            id uuid PRIMARY KEY, organization_id uuid REFERENCES organizations(id) ON DELETE CASCADE, trade_id uuid REFERENCES trades(id) ON DELETE SET NULL,
            pre_trade_thesis text, confidence_level int, market_context text, post_trade_notes text, followed_rules boolean, exit_felt_right boolean,
            tags jsonb, loss_category varchar(30), mistake_tags jsonb, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now())"""))
        for who in (ME, OTHER):
            await c.execute(text("INSERT INTO users (id, email) VALUES (:u, :e)"), {"u": who, "e": f"{who.int}@example.test"})
            await c.execute(text("INSERT INTO organizations (id, name, kind, personal_for_user_id) VALUES (:o, '', 'personal', :u)"), {"o": uuid.UUID(int=who.int + 10), "u": who})
        await c.run_sync(_migrate, "upgrade")
    sessions = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    with patch("app.api.routes.journal.AsyncSessionLocal", sessions), patch("app.core.database.AsyncSessionLocal", sessions):
        yield engine
    await drop()
    await engine.dispose()


@pytest.fixture
def caller(monkeypatch):
    who = {"id": str(ME), "email": "me@example.test", "tier": "free"}

    async def user(conn):
        return dict(who)

    async def customer(_user_id):
        return False
    monkeypatch.setattr(settings, "auth_enabled", True)
    monkeypatch.setattr(auth_deps, "load_session_user", user)
    monkeypatch.setattr(access, "is_operator", customer)
    return who


def _new(body=STOCK, **more):
    """What a freshly opened form sends."""
    return {"key": str(uuid.uuid4()), **body, **more}


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")


async def _count(engine, table):
    async with engine.connect() as c:
        return (await c.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()


async def test_a_free_customer_adds_closes_and_deletes_a_trade_and_the_desk_never_sees_it(db, caller):
    async with _client() as c:
        made = await c.post("/api/journal/trades", json={**_new(STOCK), "notes": "Breakout"})
        assert made.status_code == 201, made.text
        entry = made.json()["entry"]
        assert (entry["underlying"], entry["pnl"], entry["entry_date"], entry["post_trade_notes"]) == ("MSFT", None, "2026-12-01", "Breakout")
        closed = (await c.put(f"/api/journal/trades/{entry['id']}", json=CLOSED)).json()["entry"]
        assert closed["pnl"] == 100.0 and closed["exit_date"] == "2026-12-10" and closed["post_trade_notes"] == "Breakout"     # 10 x 10.25 - 2.50
        assert closed["manual"]["entry_price"] == "400.5" and closed["manual"]["quantity"] == "10"
        listed = (await c.get("/api/journal/entries")).json()
        assert listed["total"] == 1 and listed["entries"][0]["pnl"] == 100.0
        assert (await c.get(f"/api/journal/{entry['id']}")).json()["entry"]["pnl"] == 100.0
        assert await _count(db, "trades") == 0
        assert (await c.delete(f"/api/journal/trades/{entry['id']}")).json() == {"deleted": True}
        assert (await c.get("/api/journal/entries")).json() == {"entries": [], "total": 0}
    assert await _count(db, "manual_trades") == 0


@pytest.mark.parametrize("change,pnl", [
    ({}, 100.0), ({"side": "short"}, -105.0), ({"kind": "option", "contract": "Jan 410 call"}, 10247.5), ({"exit_price": "0", "kind": "option"}, -400502.5),
    ({"quantity": "0.5", "fees": "0"}, 5.13), ({"exit_price": "400.50", "fees": "0"}, 0.0)])
async def test_the_result(db, caller, change, pnl):
    async with _client() as c:
        assert (await c.post("/api/journal/trades", json={**_new(CLOSED), **change})).json()["entry"]["pnl"] == pnl


@pytest.mark.parametrize("change", [
    {"symbol": ""}, {"symbol": "MS FT"}, {"symbol": "<b>"}, {"quantity": "0"}, {"quantity": "-1"}, {"quantity": "NaN"}, {"quantity": "Infinity"},
    {"entry_price": "0"}, {"entry_price": "99999999"}, {"exit_price": "-1"}, {"fees": "-1"}, {"side": "buy"}, {"kind": "crypto"},
    {"closed_on": None}, {"exit_price": None}, {"closed_on": "2026-11-30"}, {"opened_on": (date.today() + timedelta(days=5)).isoformat()},
    {"opened_on": "0001-01-01"}, {"organization_id": str(uuid.UUID(int=12))}, {"notes": "x" * 5001}, {"key": None}, {"key": "1"}])
async def test_a_trade_that_makes_no_sense_is_refused_and_nothing_is_stored(db, caller, change):
    async with _client() as c:
        assert (await c.post("/api/journal/trades", json={**_new(CLOSED), **change})).status_code == 422
    assert await _count(db, "journal_entries") == 0


async def test_another_customer_can_neither_see_change_nor_delete_it(db, caller):
    async with _client() as c:
        mine = (await c.post("/api/journal/trades", json=_new(CLOSED))).json()["entry"]["id"]
        caller["id"] = str(OTHER)
        assert (await c.get("/api/journal/entries")).json()["total"] == 0
        for call in (c.get(f"/api/journal/{mine}"), c.put(f"/api/journal/trades/{mine}", json=STOCK), c.delete(f"/api/journal/trades/{mine}")):
            assert (await call).status_code == 404
        assert (await c.get("/api/journal/review/monthly/2026-12")).json()["review"]["total_trades"] == 0
        caller["id"] = str(ME)
        assert (await c.get(f"/api/journal/{mine}")).json()["entry"]["pnl"] == 100.0


async def test_an_entry_the_desk_recorded_cannot_be_changed_or_deleted_as_a_typed_one(db, caller):
    desk = uuid.uuid4()
    async with db.begin() as c:
        await c.execute(text("INSERT INTO journal_entries (id, organization_id) VALUES (:i, :o)"), {"i": desk, "o": uuid.UUID(int=11)})
    async with _client() as c:
        assert (await c.delete(f"/api/journal/trades/{desk}")).status_code == 404
        assert (await c.put(f"/api/journal/trades/{desk}", json=STOCK)).status_code == 404
        assert (await c.get("/api/journal/entries")).json()["entries"][0]["manual"] is None
    assert await _count(db, "journal_entries") == 1


async def test_the_monthly_review_states_facts_to_a_customer(db, caller):
    async with _client() as c:
        await c.post("/api/journal/trades", json=_new(CLOSED))
        await c.post("/api/journal/trades", json={**_new(CLOSED), "side": "short"})
        review = (await c.get("/api/journal/review/monthly/2026-12")).json()["review"]
    assert (review["total_trades"], review["total_pnl"], review["win_rate"]) == (2, -5.0, 0.5)
    assert review["daily_pnl"] == [{"date": "2026-12-10", "pnl": -5.0, "trades": 2}]
    assert review["recommendation"] == "2 closed trades opened this month, 50% of them profitable."


async def test_one_account_cannot_store_without_end(db, caller):
    with patch("app.api.routes.journal.MAX_MANUAL_TRADES", 1):
        async with _client() as c:
            assert [(await c.post("/api/journal/trades", json=_new(STOCK))).status_code for _ in range(2)] == [201, 409]
            caller["id"] = str(OTHER)
            assert (await c.post("/api/journal/trades", json=_new(STOCK))).status_code == 201


async def test_the_migration_refuses_to_drop_what_people_typed(db, caller):
    async with _client() as c:
        entry = (await c.post("/api/journal/trades", json=_new(STOCK))).json()["entry"]["id"]
        with pytest.raises(Exception, match="refuse to drop manual_trades"):
            async with db.begin() as conn:
                await conn.run_sync(_migrate, "downgrade")
        await c.delete(f"/api/journal/trades/{entry}")
    async with db.begin() as conn:
        await conn.run_sync(_migrate, "downgrade")
        await conn.run_sync(_migrate, "upgrade")


async def test_the_model_and_the_migration_agree(db):
    from alembic.autogenerate import compare_metadata
    from sqlalchemy import Column, MetaData, Table
    from sqlalchemy.dialects.postgresql import UUID

    from app.models.manual_trade import ManualTrade

    # Only this table and the two it points at: the shared metadata holds whatever other tests happened to import.
    alone = MetaData()
    for name in ("organizations", "journal_entries"):
        Table(name, alone, Column("id", UUID(as_uuid=True), primary_key=True))
    ManualTrade.__table__.to_metadata(alone)

    def diff(connection):
        context = MigrationContext.configure(connection, opts={"include_object": lambda o, n, kind, r, c: (n if kind == "table" else o.table.name) == "manual_trades"})
        return compare_metadata(context, alone)
    async with db.connect() as c:
        assert await c.run_sync(diff) == []
        await c.rollback()
        await c.execute(text("ALTER TABLE manual_trades DROP COLUMN fees"))
        assert await c.run_sync(diff) != [], "the comparison sees nothing"
        await c.rollback()


async def test_saving_the_same_form_again_changes_the_trade_and_never_adds_a_second(db, caller):
    import asyncio
    form = _new(STOCK, notes="first")
    async with _client() as c:
        replies = await asyncio.gather(*[c.post("/api/journal/trades", json=form) for _ in range(5)])
        assert {r.status_code for r in replies} == {201} and len({r.json()["entry"]["id"] for r in replies}) == 1
        again = (await c.post("/api/journal/trades", json={**form, **CLOSED, "notes": "corrected"})).json()["entry"]
        assert (again["pnl"], again["post_trade_notes"]) == (100.0, "corrected")
        with patch("app.api.routes.journal.MAX_MANUAL_TRADES", 1):
            assert (await c.post("/api/journal/trades", json=form)).status_code == 201                # a full journal still accepts the retry
        caller["id"] = str(OTHER)
        theirs = (await c.post("/api/journal/trades", json=form)).json()["entry"]                    # somebody else's key is just their own
        assert theirs["id"] != again["id"]
        assert (await c.get("/api/journal/entries")).json()["total"] == 1
        caller["id"] = str(ME)
        assert (await c.get("/api/journal/entries")).json()["total"] == 1
