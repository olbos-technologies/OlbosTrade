"""Execute actual revision 0047 in a disposable PostgreSQL schema.

Never use the application DATABASE_URL; test only the explicitly supplied DB.
"""
import asyncio
import importlib
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import pytest
import pytest_asyncio
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.config import Config
from sqlalchemy import text, inspect
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from app.models import brokerage_evidence as model

MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0047_canonical_brokerage_evidence.py"

def revision():
    spec = importlib.util.spec_from_file_location("ops47_revision", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def run_revision(conn, direction):
    with Operations.context(MigrationContext.configure(conn)):
        getattr(revision(), direction)()

@pytest_asyncio.fixture
async def db():
    url = os.getenv("OLBOS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    assert url.startswith("postgresql+asyncpg://")
    engine = create_async_engine(url)
    schema = "ops47_" + uuid4().hex
    a,b = uuid4(),uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await conn.execute(text("CREATE TABLE organizations (id uuid PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO organizations VALUES (:a),(:b)"),dict(a=a,b=b))
            # Preserve an existing legacy sentinel; revision 0047 must not touch it.
            await conn.execute(text("CREATE TABLE broker_execution_fills (id int PRIMARY KEY)"))
            await conn.execute(text("INSERT INTO broker_execution_fills VALUES (7)"))
            await conn.run_sync(run_revision,"upgrade")
        yield engine,schema,a,b
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()

async def scoped(conn,schema):
    await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))

async def account(conn,org,digest=b"a"*32):
    ident=uuid4()
    await conn.execute(text("INSERT INTO brokerage_accounts (id,organization_id,broker,environment,account_fingerprint,fingerprint_key_version) VALUES (:i,:o,'ibkr','paper',:d,1)"),dict(i=ident,o=org,d=digest))
    return ident

async def source(conn,org,acct):
    ident=uuid4()
    await conn.execute(text("INSERT INTO brokerage_evidence_sources VALUES (:i,:o,:a,'synthetic','fixture:test',:d,'v1',now())"),dict(i=ident,o=org,a=acct,d=b"s"*32))
    return ident

async def batch(conn,org,acct,src):
    ident=uuid4()
    await conn.execute(text("INSERT INTO brokerage_evidence_batches VALUES (:i,:o,:a,:s,'synthetic',now(),now(),now(),1,0,:d,'complete')"),dict(i=ident,o=org,a=acct,s=src,d=b"b"*32))
    return ident

async def rejected(conn,sql,params=None):
    with pytest.raises(DBAPIError):
        async with conn.begin_nested():
            await conn.execute(text(sql),params or {})

def test_ops47_single_head():
    cfg=Config()
    cfg.set_main_option("script_location",str(MIGRATION.parents[1]))
    assert ScriptDirectory.from_config(cfg).get_heads()==["0047"]
    assert revision().down_revision=="0046"

@pytest.mark.asyncio
async def test_ops47_actual_migration_and_model_parity(db):
    engine,schema,a,b=db
    async with engine.begin() as conn:
        await scoped(conn,schema)
        def compare(sync):
            inspector=inspect(sync)
            for table in (model.accounts,model.instruments,model.sources,model.batches,model.attestations):
                cols=inspector.get_columns(table.name)
                assert {c["name"] for c in cols}==set(table.c.keys())
                for c in cols:
                    expected=table.c[c["name"]]
                    assert c["nullable"]==expected.nullable
                    assert c["type"].compile(dialect=sync.dialect)==expected.type.compile(dialect=sync.dialect)
                assert {c["name"] for c in inspector.get_check_constraints(table.name)}=={c.name for c in table.constraints if c.__class__.__name__=="CheckConstraint"}
                assert {c["name"] for c in inspector.get_foreign_keys(table.name)}=={c.name for c in table.foreign_key_constraints}
        await conn.run_sync(compare)
        assert (await conn.execute(text("SELECT id FROM broker_execution_fills"))).scalar_one()==7
        await conn.run_sync(run_revision,"downgrade")
        assert (await conn.execute(text("SELECT id FROM broker_execution_fills"))).scalar_one()==7
        assert await conn.run_sync(lambda s: not inspect(s).has_table("brokerage_accounts"))
        await conn.run_sync(run_revision,"upgrade")

@pytest.mark.asyncio
async def test_ops47_scope_and_provenance(db):
    engine,schema,a,b=db
    async with engine.begin() as conn:
        await scoped(conn,schema)
        aa=await account(conn,a)
        ab=await account(conn,b,b"b"*32)
        ac=await account(conn,a,b"c"*32)
        src=await source(conn,a,aa)
        bat=await batch(conn,a,aa,src)
        await rejected(conn,"INSERT INTO brokerage_evidence_sources VALUES (:i,:o,:a,'synthetic','fixture:test',:d,'v1',now())",dict(i=uuid4(),o=b,a=aa,d=b"x"*32))
        for org,acct in [(b,ab),(a,ac)]:
            await rejected(conn,"INSERT INTO brokerage_evidence_batches VALUES (:i,:o,:a,:s,'synthetic',now(),now(),now(),1,0,:d,'complete')",dict(i=uuid4(),o=org,a=acct,s=src,d=b"x"*32))
        await rejected(conn,"INSERT INTO brokerage_evidence_sources VALUES (:i,:o,:a,'broker_api','fixture:test',:d,'v1',now())",dict(i=uuid4(),o=a,a=aa,d=b"x"*32))
        await rejected(conn,"INSERT INTO brokerage_coverage_attestations VALUES (:i,:o,:a,:b,'fills',now(),now(),now(),'review','unknown',true)",dict(i=uuid4(),o=a,a=aa,b=bat))
        await conn.execute(text("INSERT INTO brokerage_coverage_attestations VALUES (:i,:o,:a,:b,'fills',now(),now(),now(),'review','unknown',false)"),dict(i=uuid4(),o=a,a=aa,b=bat))
        await rejected(conn,"UPDATE brokerage_coverage_attestations SET verified=true")
        await rejected(conn,"DELETE FROM brokerage_accounts WHERE id=:i",dict(i=aa))
        await rejected(conn,"DELETE FROM organizations WHERE id=:i",dict(i=a))
        await rejected(conn,"TRUNCATE brokerage_coverage_attestations")
        with pytest.raises(DBAPIError):
            async with conn.begin_nested():
                await conn.run_sync(run_revision,"downgrade")

@pytest.mark.asyncio
async def test_ops47_numeric_and_identity(db):
    engine,schema,a,b=db
    async with engine.begin() as conn:
        await scoped(conn,schema)
        sql="INSERT INTO brokerage_instruments (id,broker,provider_instrument_id,specification_version,asset_class,symbol,currency,multiplier) VALUES (:i,'ibkr','123',1,'equity','TEST','USD',CAST(:m AS numeric))"
        for v in ("NaN","Infinity","-Infinity","0","-1","0.0000000000001"):
            await rejected(conn,sql,dict(i=uuid4(),m=v))
        await conn.execute(text(sql),dict(i=uuid4(),m="1"))
        await rejected(conn,sql,dict(i=uuid4(),m="1"))
        aa=await account(conn,a)
        await rejected(conn,"UPDATE brokerage_accounts SET organization_id=:o WHERE id=:i",dict(o=b,i=aa))
        await rejected(conn,"INSERT INTO brokerage_accounts (id,organization_id,broker,environment,account_fingerprint,fingerprint_key_version) VALUES (:i,:o,'ibkr','live',:d,1)",dict(i=uuid4(),o=a,d=b"z"*32))
        await rejected(conn,"INSERT INTO brokerage_accounts (id,organization_id,broker,environment,account_fingerprint,fingerprint_key_version) VALUES (:i,:o,'ibkr','paper',:d,2)",dict(i=uuid4(),o=a,d=b"z"*32))

@pytest.mark.asyncio
async def test_ops47_concurrent_duplicate_account(db):
    engine,schema,a,b=db
    ready=asyncio.Event()
    count=0
    async def contender(org):
        nonlocal count
        try:
            async with engine.begin() as conn:
                await scoped(conn,schema)
                count+=1
                if count==2:
                    ready.set()
                await asyncio.wait_for(ready.wait(),5)
                await account(conn,org)
            return True
        except DBAPIError as exc:
            assert getattr(exc.orig,"sqlstate",None)=="23505"
            return False
    outcomes=await asyncio.wait_for(asyncio.gather(contender(a),contender(b)),15)
    assert sorted(outcomes)==[False,True]
    async with engine.begin() as conn:
        await scoped(conn,schema)
        assert (await conn.execute(text("SELECT count(*) FROM brokerage_accounts"))).scalar_one()==1
