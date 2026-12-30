"""Who the operator is, answered by a real database: the designated owner, or the only user, and otherwise nobody."""
from __future__ import annotations

import os
import uuid
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.access import is_operator, operator_status
from app.core.config import settings

TEST_DB_URL = os.getenv("OLBOS_TEST_DATABASE_URL")
pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not TEST_DB_URL, reason="needs a real PostgreSQL; set OLBOS_TEST_DATABASE_URL")]
ME, CUSTOMER, GONE = (uuid.UUID(int=n) for n in (1, 2, 3))
ORG = {ME: uuid.UUID(int=11), CUSTOMER: uuid.UUID(int=12), GONE: uuid.UUID(int=13)}


@pytest_asyncio.fixture
async def people():
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)

    async def drop():
        async with engine.begin() as c:
            await c.execute(text("DROP TABLE IF EXISTS organizations CASCADE"))
            await c.execute(text("DROP TABLE IF EXISTS users CASCADE"))
    await drop()
    async with engine.begin() as c:
        await c.execute(text("CREATE TABLE users (id uuid PRIMARY KEY, is_active boolean NOT NULL)"))
        await c.execute(text("CREATE TABLE organizations (id uuid PRIMARY KEY, personal_for_user_id uuid)"))

    async def add(*users):
        async with engine.begin() as c:
            for u in users:
                await c.execute(text("INSERT INTO users VALUES (:u, :a)"), {"u": u, "a": u != GONE})
                await c.execute(text("INSERT INTO organizations VALUES (:o, :u)"), {"o": ORG[u], "u": u})
    with patch("app.core.database.AsyncSessionLocal", async_sessionmaker(bind=engine, expire_on_commit=False)), patch.object(settings, "auth_enabled", True):
        yield add
    await drop()
    await engine.dispose()


async def _operators(designated):
    with patch.object(settings, "operator_organization_id", designated):
        return {u for u in (ME, CUSTOMER, GONE, uuid.UUID(int=99)) if await is_operator(u)}


async def test_the_designated_owner_and_nobody_else(people):
    await people(ME, CUSTOMER, GONE)
    assert await _operators(str(ORG[ME])) == {ME}


@pytest.mark.parametrize("designated", ["", "not-a-uuid", str(uuid.UUID(int=77)), str(ORG[GONE])])
async def test_when_it_cannot_be_established_nobody_is(people, designated):
    await people(ME, CUSTOMER, GONE)
    assert await _operators(designated) == set()


async def test_the_only_user_is_the_operator_until_there_is_a_second_one(people):
    await people(ME)
    assert await _operators("") == {ME}
    await people(CUSTOMER)
    assert await _operators("") == set()


async def test_an_unusable_identity_or_database_is_not_the_operator(people):
    await people(ME)
    with patch.object(settings, "operator_organization_id", str(ORG[ME])):
        assert not await is_operator(None) and not await is_operator("rehearsal")
        with patch("app.core.database.AsyncSessionLocal", side_effect=OSError("down")):
            assert not await is_operator(ME)


async def test_a_customer_is_a_definite_no_and_a_failed_lookup_is_unknown(people):
    """The page hides the emergency stop on a definite no only, so a failed lookup must not read as one."""
    await people(ME, CUSTOMER)
    with patch.object(settings, "operator_organization_id", str(ORG[ME])):
        assert (await operator_status(ME), await operator_status(CUSTOMER)) == (True, False)
        with patch("app.core.database.AsyncSessionLocal", side_effect=OSError("down")):
            assert await operator_status(ME) is None
    with patch.object(settings, "operator_organization_id", ""):
        assert await operator_status(ME) is None
