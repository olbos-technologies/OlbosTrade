"""Actual disposable PostgreSQL migration and financial ledger tests."""
import asyncio
import importlib.util
import os
from pathlib import Path
from uuid import uuid4
from decimal import Decimal
import pytest
import pytest_asyncio
from sqlalchemy import text, inspect, UniqueConstraint
from sqlalchemy.exc import DBAPIError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from alembic.operations import Operations
from alembic.migration import MigrationContext
from app.models import brokerage_financial_ledger as model
from test_postgres_ops47_brokerage_evidence import chain, account, source, batch, rejected

def upgrade48(conn,direction):
    path=Path(__file__).resolve().parents[1]/"alembic/versions/0048_canonical_financial_event_ledger.py"
    spec=importlib.util.spec_from_file_location("ops48_revision",path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with Operations.context(MigrationContext.configure(conn)):
        getattr(mod,direction)()

@pytest_asyncio.fixture
async def ledger():
    url=os.getenv("OLBOS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    parsed=make_url(url)
    assert parsed.drivername=="postgresql+asyncpg" and parsed.host in ("localhost","127.0.0.1","::1") and parsed.database=="olbos_test"
    name="ops48_"+uuid4().hex
    admin=create_async_engine(url,isolation_level="AUTOCOMMIT")
    engine=None
    created=False
    try:
        async with admin.connect() as c:
            await c.execute(text(f'CREATE DATABASE "{name}"'))
            created=True
        engine=create_async_engine(parsed.set(database=name))
        async with engine.begin() as c:
            await c.run_sync(chain,"0047")
            legacy=uuid4()
            await c.execute(text("""INSERT INTO broker_execution_fills
                (id,broker,broker_account_id,broker_execution_id,contract_id,underlying,expiration,strike,option_type,signed_filled_quantity,fill_price,filled_at)
                VALUES (:i,'ibkr','DU_SYNTHETIC','fixture-exec','123','TEST','2026-12-31',100,'put',-2,1.25,now())"""),dict(i=legacy))
            before=(await c.execute(text("SELECT * FROM broker_execution_fills"))).all()
            existing=set(await c.run_sync(lambda s:inspect(s).get_table_names()))
            await c.run_sync(chain,"0048")
            assert (await c.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0048"
            assert set(await c.run_sync(lambda s:inspect(s).get_table_names()))==existing|{t.name for t in model.TABLES}
            assert (await c.execute(text("SELECT * FROM broker_execution_fills"))).all()==before
            await c.run_sync(chain,"0047",True)
            assert set(await c.run_sync(lambda s:inspect(s).get_table_names()))==existing
            await c.run_sync(chain,"0048")
            assert (await c.execute(text("SELECT * FROM broker_execution_fills"))).all()==before
            # Personal ownership is not attested by these synthetic fixtures.
            org=uuid4()
            await c.execute(text("INSERT INTO organizations (id,name,kind) VALUES (:o,'fixture','team')"),dict(o=org))
            acct=await account(c,org)
            src=await source(c,org,acct)
            bat=await batch(c,org,acct,src)
        yield engine,dict(o=org,a=acct,b=bat)
    finally:
        if engine is not None:
            await engine.dispose()
        try:
            if created:
                async with admin.connect() as c:
                    await c.execute(text(f'DROP DATABASE "{name}"'))
        finally:
            await admin.dispose()

async def event(c,s,*,key="E1",version=1,action="ORIGINAL",prior=None,canonical=None,count=1,kind="CANONICAL_EVENT",digest=b"e"*32,event_type="EXECUTION"):
    i=uuid4()
    await c.execute(text("""INSERT INTO brokerage_account_events
    (id,organization_id,brokerage_account_id,evidence_batch_id,record_kind,event_namespace,provider_event_key,event_version,event_type,revision_action,effective_at,recorded_at,supersedes_event_id,canonical_event_id,source_row_sha256,economic_sha256,expected_movement_count,normalization_version)
    VALUES (:i,:o,:a,:b,:k,'fixture',:key,:v,:typ,:act,'2026-01-01 00:00:00+00',now(),:p,:can,:raw,:d,:n,1)"""),dict(s,i=i,k=kind,key=key,v=version,typ=event_type,act=action,p=prior,can=canonical,raw=i.bytes*2,d=digest,n=count))
    return i

async def movement(c,s,i,amount="-100",index=0,category="UNSETTLED_PAYABLE"):
    await c.execute(text("""INSERT INTO brokerage_event_movements
    (id,organization_id,brokerage_account_id,event_id,movement_index,movement_type,currency,balance_category,signed_amount,effective_at)
    VALUES (:id,:o,:a,:e,:idx,'CASH','USD',:cat,CAST(:amount AS numeric),'2026-01-01 00:00:00+00')"""),dict(s,id=uuid4(),e=i,idx=index,cat=category,amount=amount))

async def seal(c,table,i):
    await c.execute(text(f"UPDATE {table} SET sealed=true WHERE id=:i"),dict(i=i))

@pytest.mark.asyncio
async def test_ops48_chain_parity_and_baseline(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        def parity(sync):
            ins=inspect(sync)
            for t in model.TABLES:
                actual=ins.get_columns(t.name)
                assert {x["name"] for x in actual}==set(t.c.keys())
                for x in actual:
                    assert x["nullable"]==t.c[x["name"]].nullable
                    assert x["type"].compile(dialect=sync.dialect)==t.c[x["name"]].type.compile(dialect=sync.dialect)
                assert {x["name"] for x in ins.get_foreign_keys(t.name)}=={x.name for x in t.foreign_key_constraints}
                assert {x["name"] for x in ins.get_check_constraints(t.name)}=={x.name for x in t.constraints if x.__class__.__name__=="CheckConstraint"}
                expected={x.name:x for x in t.foreign_key_constraints}
                for fk in ins.get_foreign_keys(t.name):
                    constraint=expected[fk["name"]]
                    assert fk["constrained_columns"]==[e.parent.name for e in constraint.elements]
                    assert fk["referred_table"]==constraint.elements[0].target_fullname.split(".")[0]
                    assert fk["referred_columns"]==[e.target_fullname.split(".")[-1] for e in constraint.elements]
                    assert fk["options"]["ondelete"]=="RESTRICT"
                assert {x["name"]:tuple(x["column_names"]) for x in ins.get_unique_constraints(t.name)}=={x.name:tuple(x.columns.keys()) for x in t.constraints if isinstance(x,UniqueConstraint)}
                indexes={x["name"]:x for x in ins.get_indexes(t.name) if not x.get("duplicates_constraint")}
                assert {n:(tuple(x["column_names"]),x["unique"]) for n,x in indexes.items()}=={x.name:(tuple(x.columns.keys()),x.unique) for x in t.indexes}
                if t is model.events:
                    predicate=indexes["uq_bae_canonical_revision"]["dialect_options"]["postgresql_where"]
                    assert "record_kind" in predicate and "CANONICAL_EVENT" in predicate
                assert ins.get_pk_constraint(t.name)["constrained_columns"]==list(t.primary_key.columns.keys())
        await c.run_sync(parity)
        i=uuid4()
        await c.execute(text("""INSERT INTO brokerage_account_baselines
        (id,organization_id,brokerage_account_id,evidence_batch_id,effective_at,recorded_at,baseline_version,expected_position_count,expected_cash_count,manifest_sha256)
        VALUES (:i,:o,:a,:b,'2026-01-01 00:00:00+00',now(),1,0,1,:d)"""),dict(s,i=i,d=b"a"*32))
        await rejected(c,"UPDATE brokerage_account_baselines SET sealed=true WHERE id=:i",dict(i=i))
        await c.execute(text("INSERT INTO brokerage_baseline_cash (id,organization_id,brokerage_account_id,baseline_id,currency,balance_category,signed_amount) VALUES (:i,:o,:a,:p,'USD','SETTLED_CASH',0)"),dict(s,i=uuid4(),p=i))
        await seal(c,"brokerage_account_baselines",i)
        await rejected(c,"UPDATE brokerage_account_baselines SET verified=true WHERE id=:i",dict(i=i))
        await rejected(c,"INSERT INTO brokerage_baseline_cash (id,organization_id,brokerage_account_id,baseline_id,currency,balance_category,signed_amount) VALUES (:i,:o,:a,:p,'EUR','SETTLED_CASH',0)",dict(s,i=uuid4(),p=i))
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await c.run_sync(upgrade48,"downgrade")

@pytest.mark.asyncio
async def test_ops48_revisions_observations_and_settlement(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        first=await event(c,s)
        await movement(c,s,first)
        await seal(c,"brokerage_account_events",first)
        obs=await event(c,s,kind="SOURCE_OBSERVATION",action="OBSERVE",canonical=first,count=0)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await movement(c,s,obs)
        await seal(c,"brokerage_account_events",obs)
        replacement=await event(c,s,version=2,action="REPLACE",prior=first)
        await movement(c,s,replacement,"-80")
        await seal(c,"brokerage_account_events",replacement)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await event(c,s,version=3,action="REPLACE",prior=first)
        void=await event(c,s,version=3,action="VOID",prior=replacement,count=0)
        await seal(c,"brokerage_account_events",void)
        assert (await c.execute(text("""SELECT count(*) FROM brokerage_event_movements m JOIN brokerage_account_events e ON e.id=m.event_id
        WHERE e.sealed AND e.record_kind='CANONICAL_EVENT' AND NOT EXISTS (SELECT 1 FROM brokerage_account_events n WHERE n.supersedes_event_id=e.id AND n.sealed)"""))).scalar_one()==0
        settlement=await event(c,s,key="S1",count=2,event_type="SETTLEMENT")
        await movement(c,s,settlement,"-100",0,"SETTLED_CASH")
        await movement(c,s,settlement,"100",1,"UNSETTLED_PAYABLE")
        await seal(c,"brokerage_account_events",settlement)
        assert (await c.execute(text("SELECT sum(signed_amount) FROM brokerage_event_movements WHERE event_id=:i"),dict(i=settlement))).scalar_one()==Decimal(0)

@pytest.mark.asyncio
async def test_ops48_unsealed_commit_and_numeric(ledger):
    engine,s=ledger
    with pytest.raises(DBAPIError):
        async with engine.begin() as c:
            await event(c,s)
    async with engine.begin() as c:
        assert (await c.execute(text("SELECT count(*) FROM brokerage_account_events"))).scalar_one()==0
        i=await event(c,s)
        for value in ("NaN","Infinity","-Infinity","0","0.0000000000001"):
            with pytest.raises(DBAPIError):
                async with c.begin_nested():
                    await movement(c,s,i,value)
        await movement(c,s,i,"-0.125")
        await seal(c,"brokerage_account_events",i)
        for t in ("brokerage_account_events","brokerage_event_movements"):
            await rejected(c,f"UPDATE {t} SET id=id")
            await rejected(c,f"DELETE FROM {t}")
            await rejected(c,f"TRUNCATE {t} CASCADE")

@pytest.mark.asyncio
async def test_ops48_concurrent_event_and_late_child(ledger):
    engine,s=ledger
    ready=asyncio.Event()
    n=0
    async def contender():
        nonlocal n
        try:
            async with engine.begin() as c:
                n+=1
                if n==2: ready.set()
                await asyncio.wait_for(ready.wait(),5)
                i=await event(c,s)
                await movement(c,s,i)
                await seal(c,"brokerage_account_events",i)
            return i
        except DBAPIError as exc:
            assert getattr(exc.orig,"sqlstate",None)=="23505"
            return None
    result=await asyncio.wait_for(asyncio.gather(contender(),contender()),15)
    assert sum(i is not None for i in result)==1
    i=next(i for i in result if i is not None)
    async with engine.begin() as c:
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await movement(c,s,i,index=1)
        assert (await c.execute(text("SELECT count(*) FROM brokerage_event_movements"))).scalar_one()==1

@pytest.mark.asyncio
async def test_ops48_concurrent_uncommitted_parent_and_seal(ledger):
    engine,s=ledger
    async with engine.connect() as owner:
        async with owner.begin():
            i=await event(owner,s)
            await movement(owner,s,i)
            # A separate transaction cannot see an uncommitted parent.
            async with engine.begin() as rival:
                await rejected(rival,"INSERT INTO brokerage_event_movements (id,organization_id,brokerage_account_id,event_id,movement_index,movement_type,currency,balance_category,signed_amount,effective_at) VALUES (:id,:o,:a,:e,1,'CASH','USD','SETTLED_CASH',1,'2026-01-01 00:00:00+00')",dict(s,id=uuid4(),e=i))
            await seal(owner,"brokerage_account_events",i)
            async with engine.begin() as rival:
                with pytest.raises(DBAPIError):
                    async with rival.begin_nested():
                        await movement(rival,s,i,index=1)
        # After commit the parent is visible but sealed. No late insertion.
        async with engine.begin() as rival:
            with pytest.raises(DBAPIError):
                async with rival.begin_nested():
                    await movement(rival,s,i,index=1)
            assert (await rival.execute(text("SELECT count(*) FROM brokerage_event_movements WHERE event_id=:i"),dict(i=i))).scalar_one()==1

@pytest.mark.asyncio
async def test_ops48_cross_account_revision_and_observation(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        first=await event(c,s)
        await movement(c,s,first)
        await seal(c,"brokerage_account_events",first)
        other=uuid4()
        await c.execute(text("INSERT INTO organizations (id,name,kind) VALUES (:o,'fixture2','team')"),dict(o=other))
        for org,token in ((s["o"],b"x"*32),(other,b"y"*32)):
            a=await account(c,org,token)
            src=await source(c,org,a)
            b=await batch(c,org,a,src)
            foreign=dict(o=org,a=a,b=b)
            for kwargs in (dict(version=2,action="REPLACE",prior=first),dict(kind="SOURCE_OBSERVATION",action="OBSERVE",canonical=first,count=0)):
                with pytest.raises(DBAPIError):
                    async with c.begin_nested():
                        await event(c,foreign,**kwargs)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await event(c,s,kind="SOURCE_OBSERVATION",action="OBSERVE",canonical=first,count=0,digest=b"z"*32)
        obs=await event(c,s,kind="SOURCE_OBSERVATION",action="OBSERVE",canonical=first,count=0)
        await seal(c,"brokerage_account_events",obs)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await event(c,s,kind="SOURCE_OBSERVATION",action="OBSERVE",canonical=obs,count=0)
        void=await event(c,s,version=2,action="VOID",prior=first,count=0)
        await seal(c,"brokerage_account_events",void)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await event(c,s,version=3,action="REPLACE",prior=void)

@pytest.mark.asyncio
async def test_ops48_settlement_must_clear_obligation(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        for key,legs in (("bad1",[("UNSETTLED_PAYABLE","100"),("UNSETTLED_RECEIVABLE","-100")]),("bad2",[("SETTLED_CASH","100"),("UNSETTLED_PAYABLE","-100")]),("bad3",[("SETTLED_CASH","-100"),("UNSETTLED_PAYABLE","99")])):
            with pytest.raises(DBAPIError):
                async with c.begin_nested():
                    i=await event(c,s,key=key,count=2,event_type="SETTLEMENT")
                    for n,(category,amount) in enumerate(legs):
                        await movement(c,s,i,amount,n,category)
                    await seal(c,"brokerage_account_events",i)
        assert (await c.execute(text("SELECT count(*) FROM brokerage_account_events"))).scalar_one()==0

@pytest.mark.asyncio
async def test_ops48_temp_shadow_cannot_bypass_seal(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        i=await event(c,s)
        await movement(c,s,i)
        await seal(c,"brokerage_account_events",i)
        await c.execute(text("CREATE TEMP TABLE brokerage_account_events AS SELECT * FROM public.brokerage_account_events"))
        await c.execute(text("UPDATE pg_temp.brokerage_account_events SET sealed=false"))
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await c.execute(text("""INSERT INTO public.brokerage_event_movements
                (id,organization_id,brokerage_account_id,event_id,movement_index,movement_type,currency,balance_category,signed_amount,effective_at)
                VALUES (:id,:o,:a,:e,1,'CASH','USD','SETTLED_CASH',1,'2026-01-01 00:00:00+00')"""),dict(s,id=uuid4(),e=i))
        assert (await c.execute(text("SELECT count(*) FROM public.brokerage_event_movements"))).scalar_one()==1

def test_ops48_function_dollar_quote_integrity():
    path=Path(__file__).resolve().parents[1]/"alembic/versions/0048_canonical_financial_event_ledger.py"
    spec=importlib.util.spec_from_file_location("ops48_delimiter_revision",path)
    mod=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert len(mod.FUNCTIONS)==4
    for statement in mod.FUNCTIONS:
        assert statement.count("$$")==2
        assert "AS $$" in statement
        assert statement.endswith("END $$")
