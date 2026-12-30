"""The scorecard's reads against a real PostgreSQL: the market's own clock across the daylight-saving change, and whose trades count."""
from __future__ import annotations

import os
import uuid
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.models.risk_state import PortfolioSnapshot
from app.services import spy_scorecard as sc

TEST_DB_URL = os.getenv("OLBOS_TEST_DATABASE_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not TEST_DB_URL, reason="needs a real PostgreSQL; set OLBOS_TEST_DATABASE_URL")]
ET = ZoneInfo("America/New_York")
ME = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
DAYS = [date(2026, 10, 30), date(2026, 11, 2), date(2026, 11, 3)]        # the clocks changed on 1 November


@pytest_asyncio.fixture
async def session():
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    async with engine.begin() as conn:
        for table in ("portfolio_snapshots", "trades"):
            await conn.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))
        await conn.run_sync(PortfolioSnapshot.__table__.create)
        await conn.execute(text("CREATE TABLE trades (id uuid PRIMARY KEY, organization_id uuid, status text, strategy text, exit_date timestamptz)"))
    async with async_sessionmaker(bind=engine, expire_on_commit=False)() as db:
        yield db
    async with engine.begin() as conn:
        for table in ("portfolio_snapshots", "trades"):
            await conn.execute(text(f"DROP TABLE IF EXISTS {table} CASCADE"))
    await engine.dispose()


async def test_closing_values_and_trades_are_read_as_the_market_and_the_owner_see_them(session):
    for day, value in zip(DAYS, (1_000_000, 1_000_400, 1_000_900)):
        for hour, minute, extra in ((12, 0, 7_777), (15, 55, 1), (16, 3, 0), (17, 10, 5_555)):
            session.add(PortfolioSnapshot(timestamp=datetime(day.year, day.month, day.day, hour, minute, tzinfo=ET), total_value=value + extra,
                                          cash=1, open_position_count=2, trading_mode="normal", consecutive_losses=0, trades_today=0))
    await session.flush()
    late, before = datetime(2026, 11, 2, 11, tzinfo=ET), datetime(2026, 10, 30, 11, tzinfo=ET)
    for org, status, strategy, exit_date in ((ME, "closed", "equity", late), (ME, "closed", "adopted_untracked", late), (ME, "open", "equity", None),
                                             (ME, "closed", "equity", before), (None, "closed", "equity", late)):
        await session.execute(text("INSERT INTO trades VALUES (:i, :o, :s, :t, :x)"), dict(i=uuid.uuid4(), o=org, s=status, t=strategy, x=exit_date))
    spy = AsyncMock(return_value=dict(zip(DAYS, (100.0, 101.0, 102.0))))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 11, 3, 17, tzinfo=ET).astimezone(tz)
    with patch.object(sc, "fetch_spy", spy), patch.object(sc, "datetime", Clock), patch.object(settings, "trading_capital_base_equity", 100_000.0), \
         patch.object(settings, "trading_capital_base_options", 25_000.0):
        out = await sc.load(session, ME)
    assert [p["desk"] for p in out["curve"]] == [0.0, 400.0, 900.0] and out["base"] == 125_000.0
    assert out["spy"]["profit"] == 2500.0 and out["closed_trades"] == 1
    assert out["status"] == "too_early" and out["sessions_behind"] == 0 and out["interest_up_to"] > 0
