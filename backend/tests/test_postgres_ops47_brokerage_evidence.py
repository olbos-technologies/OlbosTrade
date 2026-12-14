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
from alembic.runtime.environment import EnvironmentContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from alembic.config import Config
from sqlalchemy import text, inspect
from sqlalchemy.engine import make_url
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
    assert ScriptDirectory.from_config(cfg).get_heads()==["0049"]
    assert ScriptDirectory.from_config(cfg).get_revision("0049").down_revision=="0048"
    assert ScriptDirectory.from_config(cfg).get_revision("0048").down_revision=="0047"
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
                expected_fks={c.name: c for c in table.foreign_key_constraints}
                for fk in inspector.get_foreign_keys(table.name):
                    expected=expected_fks[fk["name"]]
                    assert fk["constrained_columns"]==[e.parent.name for e in expected.elements]
                    assert fk["referred_table"]==expected.elements[0].target_fullname.split(".")[0]
                    assert fk["referred_columns"]==[e.target_fullname.split(".")[-1] for e in expected.elements]
                    assert fk["options"]["ondelete"]=="RESTRICT"
                from sqlalchemy import UniqueConstraint
                assert {c["name"]:tuple(c["column_names"]) for c in inspector.get_unique_constraints(table.name)}=={c.name:tuple(c.columns.keys()) for c in table.constraints if isinstance(c,UniqueConstraint)}
                actual_indexes={c["name"]:(tuple(c["column_names"]),c["unique"]) for c in inspector.get_indexes(table.name) if not c.get("duplicates_constraint")}
                assert actual_indexes=={ix.name:(tuple(ix.columns.keys()),ix.unique) for ix in table.indexes}
                assert inspector.get_pk_constraint(table.name)["constrained_columns"]==list(table.primary_key.columns.keys())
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

def chain(conn, target, downgrade=False):
    """Use Alembic's actual revision graph and migration runner on this connection.

    Do not run env.py: it overrides the URL from application settings.
    """
    cfg=Config()
    cfg.set_main_option("script_location",str(MIGRATION.parents[1]))
    scripts=ScriptDirectory.from_config(cfg)
    def steps(current, context):
        if downgrade:
            return scripts._downgrade_revs(target,current)
        return scripts._upgrade_revs(target,current)
    with EnvironmentContext(cfg,scripts,fn=steps) as env:
        env.configure(connection=conn)
        with env.begin_transaction():
            env.run_migrations()

@pytest.mark.asyncio
async def test_ops47_full_historical_chain():
    url=os.getenv("OLBOS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    parsed=make_url(url)
    assert parsed.drivername=="postgresql+asyncpg"
    # Fresh DATABASE rather than schema: historical migrations may address public.
    # Refuse remote endpoints and non-test database names.
    assert parsed.host in ("localhost","127.0.0.1","::1")
    assert parsed.database=="olbos_test"
    name="ops47_chain_"+uuid4().hex
    admin=create_async_engine(url,isolation_level="AUTOCOMMIT")
    engine=None
    created=False
    try:
        async with admin.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{name}"'))
            created=True
        engine=create_async_engine(parsed.set(database=name))
        async with engine.begin() as conn:
            await conn.run_sync(chain,"0046")
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0046"
            legacy=uuid4()
            await conn.execute(text("""INSERT INTO broker_execution_fills
                (id,broker,broker_account_id,broker_execution_id,contract_id,underlying,
                 expiration,strike,option_type,signed_filled_quantity,fill_price,filled_at)
                VALUES (:i,'ibkr','DU_SYNTHETIC','fixture-exec','123','TEST','2026-12-31',100,'put',-2,1.25,now())"""),dict(i=legacy))
            before=(await conn.execute(text("SELECT * FROM broker_execution_fills WHERE id=:i"),dict(i=legacy))).one()
            existing=set(await conn.run_sync(lambda s:inspect(s).get_table_names()))
            assert len(existing)>=40
            await conn.run_sync(chain,"0047")
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0047"
            expected={t.name for t in (model.accounts,model.instruments,model.sources,model.batches,model.attestations)}
            assert set(await conn.run_sync(lambda s:inspect(s).get_table_names()))==existing|expected
            assert (await conn.execute(text("SELECT * FROM broker_execution_fills WHERE id=:i"),dict(i=legacy))).one()==before
            for table in expected:
                assert (await conn.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()==0
            await conn.run_sync(chain,"0046",True)
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0046"
            assert set(await conn.run_sync(lambda s:inspect(s).get_table_names()))==existing
            assert (await conn.execute(text("SELECT * FROM broker_execution_fills WHERE id=:i"),dict(i=legacy))).one()==before
            await conn.run_sync(chain,"0047")
            assert (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0047"
    finally:
        if engine is not None:
            await engine.dispose()
        try:
            if created:
                async with admin.connect() as conn:
                    await conn.execute(text(f'DROP DATABASE "{name}"'))
        finally:
            await admin.dispose()

@pytest.mark.asyncio
async def test_ops47_all_mutation_triggers_and_scope(db):
    engine,schema,a,b=db
    async with engine.begin() as conn:
        await scoped(conn,schema)
        aa=await account(conn,a)
        bb=await account(conn,b,b"b"*32)
        src=await source(conn,a,aa)
        bat=await batch(conn,a,aa,src)
        await conn.execute(text("INSERT INTO brokerage_coverage_attestations VALUES (:i,:o,:a,:b,'fills',now(),now(),now(),'review','unknown',false)"),dict(i=uuid4(),o=a,a=aa,b=bat))
        await conn.execute(text("INSERT INTO brokerage_instruments (id,broker,provider_instrument_id,specification_version,asset_class,symbol,currency,multiplier) VALUES (:i,'ibkr','123',1,'equity','TEST','USD',1)"),dict(i=uuid4()))
        for table in (model.accounts,model.instruments,model.sources,model.batches,model.attestations):
            for sql in (f"UPDATE {table.name} SET id=id",f"DELETE FROM {table.name}",f"TRUNCATE {table.name} CASCADE"):
                with pytest.raises(DBAPIError) as err:
                    async with conn.begin_nested():
                        await conn.execute(text(sql))
                assert getattr(err.value.orig,"sqlstate",None)=="55000"
            assert (await conn.execute(text(f"SELECT count(*) FROM {table.name}"))).scalar_one()>0
        await rejected(conn,"INSERT INTO brokerage_coverage_attestations VALUES (:i,:o,:a,:b,'fills',now(),now(),now(),'review','unknown',false)",dict(i=uuid4(),o=b,a=bb,b=bat))
        await rejected(conn,"INSERT INTO brokerage_evidence_batches VALUES (:i,:o,:a,:s,'synthetic','-infinity','infinity','infinity',1,0,:d,'complete')",dict(i=uuid4(),o=a,a=aa,s=src,d=b"x"*32))
        await rejected(conn,"INSERT INTO brokerage_evidence_sources VALUES (:i,:o,:a,'synthetic','fixture:test',:d,'v1','infinity')",dict(i=uuid4(),o=a,a=aa,d=b"x"*32))
        for value in ("NaN","Infinity","-Infinity","0","0.0000000000001"):
            await rejected(conn,"INSERT INTO brokerage_instruments (id,broker,provider_instrument_id,specification_version,asset_class,symbol,currency,multiplier,expiration,strike,option_right) VALUES (:i,'ibkr','456',1,'option','TEST','USD',100,'2026-12-31',CAST(:v AS numeric),'C')",dict(i=uuid4(),v=value))
