"""Disposable PostgreSQL order evidence acceptance, no broker or application DB."""
import asyncio
import os
from datetime import datetime, timezone
from uuid import uuid4
import pytest
import pytest_asyncio
from sqlalchemy import text, inspect, UniqueConstraint
from sqlalchemy.exc import DBAPIError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from app.models import brokerage_order_evidence as model
from test_postgres_ops47_brokerage_evidence import chain, account, source, batch, rejected
from test_postgres_ops48_financial_ledger import event, movement, seal as seal48

@pytest_asyncio.fixture
async def ledger():
    url=os.getenv("OLBOS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    parsed=make_url(url)
    assert parsed.drivername=="postgresql+asyncpg" and parsed.host in ("localhost","127.0.0.1","::1") and parsed.database=="olbos_test"
    name="ops49_"+uuid4().hex
    admin=create_async_engine(url,isolation_level="AUTOCOMMIT")
    engine=None
    created=False
    try:
        async with admin.connect() as c:
            await c.execute(text(f'CREATE DATABASE "{name}"'))
            created=True
        engine=create_async_engine(parsed.set(database=name))
        async with engine.begin() as c:
            await c.run_sync(chain,"0048")
            legacy=uuid4()
            await c.execute(text("""INSERT INTO broker_execution_fills
                (id,broker,broker_account_id,broker_execution_id,contract_id,underlying,expiration,strike,option_type,signed_filled_quantity,fill_price,filled_at)
                VALUES (:i,'ibkr','DU_SYNTHETIC','fixture-exec','123','TEST','2026-12-31',100,'put',-2,1.25,now())"""),dict(i=legacy))
            # Seed pre-existing OMS and reconciliation data before 0049.
            legacy_org, legacy_intent, legacy_order, legacy_attempt = (uuid4() for _ in range(4))
            corr, snapshot = uuid4(), uuid4()
            await c.execute(text(
                "INSERT INTO organizations (id,name,kind) VALUES (:i,'legacy fixture','team')"
            ), dict(i=legacy_org))
            await c.execute(text("""
                INSERT INTO trade_intents
                    (id,organization_id,source,execution_mode,environment,asset_class,
                     symbol_display,side,quantity,order_type,idempotency_key,correlation_id)
                VALUES (:i,:org,'manual','manual','paper','equity','TEST','buy',1,
                        'limit',:key,:corr)
            """), dict(i=legacy_intent, org=legacy_org, key=str(legacy_intent), corr=corr))
            await c.execute(text("""
                INSERT INTO oms_orders
                    (id,organization_id,intent_id,environment,symbol_display,asset_class,
                     side,order_type,quantity,correlation_id,updated_at)
                VALUES (:i,:org,:intent,'paper','TEST','equity','buy','limit',1,:corr,now())
            """), dict(i=legacy_order, org=legacy_org, intent=legacy_intent, corr=corr))
            await c.execute(text("""
                INSERT INTO oms_order_attempts (id,order_id,attempt_number,client_order_id)
                VALUES (:i,:order,1,:client)
            """), dict(i=legacy_attempt, order=legacy_order, client=str(legacy_attempt)))
            await c.execute(text("""
                INSERT INTO reconciliation_snapshots
                    (id,status,clean,source,broker_name,broker_position_count,
                     db_open_trade_count,untracked_at_broker,phantom_in_db,
                     quantity_mismatches,warnings,checked_at)
                VALUES (:i,'warning',false,'system','synthetic',1,0,
                        CAST('["TEST"]' AS jsonb),CAST('[]' AS jsonb),
                        CAST('[]' AS jsonb),CAST('["fixture"]' AS jsonb),now())
            """), dict(i=snapshot))
            preserved_tables = ("broker_execution_fills", "trade_intents", "oms_orders",
                                "oms_order_attempts", "reconciliation_snapshots")
            async def read_preserved():
                return {table: (await c.execute(text("SELECT * FROM " + table))).all()
                        for table in preserved_tables}
            before = await read_preserved()
            assert all(len(rows) == 1 for rows in before.values())
            existing=set(await c.run_sync(lambda s:inspect(s).get_table_names()))
            await c.run_sync(chain,"0049")
            assert (await c.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0049"
            assert set(await c.run_sync(lambda s:inspect(s).get_table_names()))==existing|{t.name for t in model.TABLES}
            assert await read_preserved() == before
            await c.run_sync(chain,"0048",True)
            assert set(await c.run_sync(lambda s:inspect(s).get_table_names()))==existing
            assert await read_preserved() == before
            await c.run_sync(chain,"0049")
            assert await read_preserved() == before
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


async def identity(c,s,perm=1):
    i=uuid4()
    await c.execute(text("""INSERT INTO brokerage_order_identities
      (id,organization_id,brokerage_account_id,evidence_batch_id,provider_permanent_order_id,first_observed_at,recorded_at,identity_sha256)
      VALUES (:i,:o,:a,:b,:perm,'2026-01-01 00:00:00+00',now(),:d)"""),dict(s,i=i,perm=perm,d=i.bytes*2))
    return i

async def observation(c,s,kind,session,**kw):
    i=uuid4()
    values=dict(id=i,organization_id=s["o"],brokerage_account_id=s["a"],evidence_batch_id=s["b"],
                record_kind=kind,session_generation_id=session,observed_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                source_row_sha256=i.bytes*2,normalized_sha256=i.bytes*2,schema_version=1,**kw)
    # Only fixture-owned column names are used.
    columns=", ".join(values)+", recorded_at"
    binds=", ".join("CAST(:observed_at AS timestamptz)" if k=="observed_at" else ":"+k for k in values)+", now()"
    await c.execute(text("INSERT INTO brokerage_order_observations ("+columns+") VALUES ("+binds+")"),values)
    return i

async def register_session(c,s,session,**extra):
    values=dict(i=session,o=s["o"],a=s["a"],b=s["b"])
    values.update(extra)
    await c.execute(text("""
        INSERT INTO brokerage_session_generations
            (id,organization_id,brokerage_account_id,evidence_batch_id,first_observed_at,recorded_at)
        VALUES (:i,:o,:a,:b,'2026-01-01 00:00:00+00',now())
        ON CONFLICT (id) DO NOTHING
    """), values)

async def capture(c,s,session,n=1,complete=True):
    await register_session(c,s,session)
    return await observation(c,s,"CAPTURE",session,expected_state_count=n,capture_completed=complete)

async def register_alias(c,s,session,order,client=2,order_id=7,ignore_conflict=True):
    suffix = " ON CONFLICT ON CONSTRAINT uq_bsa_alias DO NOTHING" if ignore_conflict else ""
    await c.execute(text("""
        INSERT INTO brokerage_session_order_aliases
            (id,organization_id,brokerage_account_id,session_generation_id,
             order_identity_id,evidence_batch_id,broker_client_id,broker_session_order_id,
             first_observed_at,recorded_at)
        VALUES (:i,:o,:a,:ses,:ord,:b,:client,:orderid,'2026-01-01 00:00:00+00',now())
    """ + suffix),dict(s,i=uuid4(),ses=session,ord=order,client=client,orderid=order_id))

async def state(c,s,session,cap,order,**kw):
    values=dict(parent_observation_id=cap,order_identity_id=order,expected_leg_count=1,expected_claim_count=0,
      broker_status="Submitted",order_type="LMT",side="BUY",time_in_force="DAY",relationship_state="NONE",
      origin_classification="UNATTRIBUTED",broker_client_id=2,broker_session_order_id=7)
    values.update(kw)
    if values["broker_client_id"] is not None and values["broker_session_order_id"] is not None:
        await register_alias(c,s,session,order,values["broker_client_id"],values["broker_session_order_id"])
    return await observation(c,s,"ORDER_STATE",session,**values)

async def instrument(c):
    i=uuid4()
    await c.execute(text("""INSERT INTO brokerage_instruments
      (id,broker,provider_instrument_id,specification_version,asset_class,symbol,currency,multiplier)
      VALUES (:i,'ibkr','123',1,'equity','TEST','USD',1)"""),dict(i=i))
    return i

async def leg(c,s,session,st,order,inst,index=0,ratio=1):
    return await observation(c,s,"ORDER_LEG",session,parent_observation_id=st,order_identity_id=order,
      instrument_id=inst,leg_index=index,leg_action="BUY",leg_ratio=ratio,leg_exchange="SMART",sealed=True)

async def seal(c,i):
    await c.execute(text("UPDATE brokerage_order_observations SET sealed=true WHERE id=:i"),dict(i=i))

async def run(c,s,session,cap,**kw):
    values=dict(id=uuid4(),organization_id=s["o"],brokerage_account_id=s["a"],order_capture_id=cap,
      session_generation_id=session,algorithm_version=1,input_manifest_sha256=b"a"*32,result_sha256=b"b"*32,
      diagnostic_status="INCOMPLETE")
    values.update(kw)
    cols=", ".join(values)+", started_at, completed_at, findings"
    binds=", ".join(":"+k for k in values)+", now(), now(), '[]'::jsonb"
    await c.execute(text("INSERT INTO brokerage_reconciliation_runs ("+cols+") VALUES ("+binds+")"),values)

@pytest.mark.asyncio
async def test_ops49_chain_and_parity(ledger):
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
                assert ins.get_pk_constraint(t.name)["constrained_columns"]==list(t.primary_key.columns.keys())
        await c.run_sync(parity)
        assert (await c.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()=="0049"

@pytest.mark.asyncio
async def test_ops49_database_model_expression_parity(ledger):
    """Compare actual and ORM checks, defaults and index predicates using PostgreSQL."""
    engine, _ = ledger
    async with engine.begin() as conn:
        def compare(sync):
            preparer = sync.dialect.identifier_preparer
            q = preparer.quote
            schema = sync.execute(text("SELECT current_schema()")).scalar_one()
            for table in model.TABLES:
                original = q(schema) + "." + q(table.name)
                mirror_name = "ops49_mirror_" + table.name
                mirror = "pg_temp." + q(mirror_name)
                sync.exec_driver_sql(
                    "CREATE TEMP TABLE " + mirror + " (LIKE " + original + ")"
                )
                for constraint in table.constraints:
                    if constraint.__class__.__name__ != "CheckConstraint":
                        continue
                    expression = str(constraint.sqltext.compile(dialect=sync.dialect))
                    sync.exec_driver_sql(
                        "ALTER TABLE " + mirror + " ADD CONSTRAINT " +
                        q(constraint.name) + " CHECK (" + expression + ")"
                    )
                for column in table.columns:
                    if column.server_default is not None:
                        expression = str(column.server_default.arg.compile(dialect=sync.dialect))
                        sync.exec_driver_sql(
                            "ALTER TABLE " + mirror + " ALTER COLUMN " +
                            q(column.name) + " SET DEFAULT " + expression
                        )
                for index in table.indexes:
                    predicate = index.dialect_options["postgresql"]["where"]
                    if predicate is None:
                        continue
                    expression = str(predicate.compile(dialect=sync.dialect))
                    columns = ", ".join(q(c.name) for c in index.columns)
                    sync.exec_driver_sql(
                        "CREATE " + ("UNIQUE " if index.unique else "") +
                        "INDEX " + q("mirror_" + index.name) + " ON " +
                        mirror + " (" + columns + ") WHERE " + expression
                    )

                def checks(relation):
                    return dict(sync.execute(text(
                        "SELECT conname, pg_get_expr(conbin, conrelid) "
                        "FROM pg_constraint WHERE conrelid=to_regclass(:rel) "
                        "AND contype='c'"
                    ), {"rel": relation}).all())

                def defaults(relation):
                    return dict(sync.execute(text(
                        "SELECT a.attname, pg_get_expr(d.adbin, d.adrelid) "
                        "FROM pg_attribute a JOIN pg_attrdef d "
                        "ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
                        "WHERE a.attrelid=to_regclass(:rel)"
                    ), {"rel": relation}).all())

                def predicates(relation, prefix):
                    rows = sync.execute(text(
                        "SELECT i.relname, pg_get_expr(x.indpred, x.indrelid) "
                        "FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid "
                        "WHERE x.indrelid=to_regclass(:rel) AND x.indpred IS NOT NULL"
                    ), {"rel": relation}).all()
                    return {name[len(prefix):]: expression for name, expression in rows}

                assert checks(original) == checks(mirror)
                assert defaults(original) == defaults(mirror)
                assert predicates(original, "") == predicates(mirror, "mirror_")

        await conn.run_sync(compare)


@pytest.mark.asyncio
async def test_ops49_installed_trigger_contract(ledger):
    """Verify trigger events, enablement, deferred sealing and pinned lookup path."""
    engine, _ = ledger
    async with engine.begin() as c:
        schema = (await c.execute(text("SELECT current_schema()"))).scalar_one()
        rows = (await c.execute(text("""
            SELECT cls.relname, trg.tgname, trg.tgtype, CAST(trg.tgenabled AS text) AS tgenabled,
                   trg.tgdeferrable, trg.tginitdeferred, proc.proname,
                   proc_ns.nspname, proc.proconfig
              FROM pg_trigger trg
              JOIN pg_class cls ON cls.oid=trg.tgrelid
              JOIN pg_namespace ns ON ns.oid=cls.relnamespace
              JOIN pg_proc proc ON proc.oid=trg.tgfoid
              JOIN pg_namespace proc_ns ON proc_ns.oid=proc.pronamespace
             WHERE ns.nspname=:schema AND NOT trg.tgisinternal
               AND cls.relname IN ('brokerage_order_identities',
                                   'brokerage_order_observations',
                                   'brokerage_reconciliation_runs',
                                   'brokerage_session_generations',
                                   'brokerage_session_order_aliases')
        """), {"schema": schema})).all()
        actual = {(r.relname, r.tgname):
                  (r.tgtype, r.tgenabled, r.tgdeferrable, r.tginitdeferred,
                   r.proname, r.nspname) for r in rows}
        # tgtype bits: ROW=1, BEFORE=2, INSERT=4, DELETE=8,
        # UPDATE=16, TRUNCATE=32; a constraint trigger is AFTER ROW.
        expected = {}
        for table in ("brokerage_order_identities", "brokerage_order_observations",
                      "brokerage_reconciliation_runs", "brokerage_session_generations", "brokerage_session_order_aliases"):
            expected[(table, "ops49_truncate")] = (34, "O", False, False, "ops49_immutable", schema)
        for table in ("brokerage_order_identities", "brokerage_reconciliation_runs",
                      "brokerage_session_generations", "brokerage_session_order_aliases"):
            expected[(table, "ops49_mutation")] = (27, "O", False, False, "ops49_immutable", schema)
        for table in ("brokerage_order_identities", "brokerage_order_observations",
                      "brokerage_session_generations", "brokerage_session_order_aliases"):
            expected[(table, "ops49_a_batch")] = (7, "O", False, False, "ops49_batch", schema)
        expected[("brokerage_order_observations", "ops49_b_observation")] = (
            31, "O", False, False, "ops49_observation", schema)
        expected[("brokerage_order_observations", "ops49_seal")] = (
            5, "O", True, True, "ops49_require_sealed", schema)
        expected[("brokerage_reconciliation_runs", "ops49_run")] = (
            7, "O", False, False, "ops49_run", schema)
        assert actual == expected
        for row in rows:
            assert row.proconfig is not None
            paths = [v for v in row.proconfig if v.startswith("search_path=")]
            assert paths == [f"search_path=pg_catalog, {schema}, pg_temp"]


@pytest.mark.asyncio
async def test_ops49_scoped_unverified_session_generation(ledger):
    engine, s = ledger
    async with engine.begin() as c:
        session = uuid4()
        with pytest.raises(DBAPIError, match="invalid session generation"):
            async with c.begin_nested():
                await observation(c,s,"CAPTURE",session,expected_state_count=0,capture_completed=True)
        await register_session(c,s,session)
        assert (await c.execute(text(
            "SELECT verified FROM brokerage_session_generations WHERE id=:i"
        ),dict(i=session))).scalar_one() is False
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await c.execute(text("""
                    INSERT INTO brokerage_session_generations
                      (id,organization_id,brokerage_account_id,evidence_batch_id,first_observed_at,recorded_at,verified)
                    VALUES (:i,:o,:a,:b,'2026-01-01 00:00:00+00',now(),true)
                """),dict(s,i=uuid4()))
        foreign_account = await account(c,s["o"],b"x"*32)
        foreign_source = await source(c,s["o"],foreign_account)
        foreign_batch = await batch(c,s["o"],foreign_account,foreign_source)
        foreign = dict(o=s["o"],a=foreign_account,b=foreign_batch)
        with pytest.raises(DBAPIError, match="invalid session generation"):
            async with c.begin_nested():
                await observation(c,foreign,"CAPTURE",session,expected_state_count=0,capture_completed=True)
        cap = await capture(c,s,session,0)
        await seal(c,cap)
        with pytest.raises(DBAPIError) as exc:
            async with c.begin_nested():
                await c.execute(text(
                    "UPDATE brokerage_session_generations SET verified=true WHERE id=:i"
                ),dict(i=session))
        assert getattr(exc.value.orig,"sqlstate",None)=="55000"
        await run(c,s,session,cap)


@pytest.mark.asyncio
async def test_ops49_alias_binding_across_captures(ledger):
    engine, s = ledger
    async with engine.begin() as c:
        session = uuid4()
        first = await identity(c,s,1)
        second = await identity(c,s,2)
        inst = await instrument(c)
        cap = await capture(c,s,session)
        st = await state(c,s,session,cap,first)
        await leg(c,s,session,st,first,inst)
        await seal(c,st)
        await seal(c,cap)

        cap2 = await capture(c,s,session)
        with pytest.raises(DBAPIError) as err:
            async with c.begin_nested():
                await state(c,s,session,cap2,second)
        assert getattr(err.value.orig,"sqlstate",None) == "23503"
        st2 = await state(c,s,session,cap2,first)
        await leg(c,s,session,st2,first,inst)
        await seal(c,st2)
        await seal(c,cap2)

        # Alias values can be reused in a different generation.
        other_session = uuid4()
        cap3 = await capture(c,s,other_session)
        st3 = await state(c,s,other_session,cap3,second)
        await leg(c,s,other_session,st3,second,inst)
        await seal(c,st3)
        await seal(c,cap3)
        rows = (await c.execute(text("""
            SELECT session_generation_id,order_identity_id,verified
              FROM brokerage_session_order_aliases
             WHERE broker_client_id=2 AND broker_session_order_id=7
        """))).all()
        assert {(r.session_generation_id,r.order_identity_id,r.verified) for r in rows} == {
            (session,first,False), (other_session,second,False)
        }


@pytest.mark.asyncio
async def test_ops49_alias_binding_cannot_be_forged_or_inferred(ledger):
    """Use direct inserts so the fixture's alias registration cannot mask a missing FK."""
    engine, s = ledger
    async with engine.begin() as c:
        session, other_session = uuid4(), uuid4()
        order = await identity(c,s)
        inst = await instrument(c)
        await register_session(c,s,other_session)
        await register_alias(c,s,other_session,order)
        cap = await capture(c,s,session)
        values = dict(parent_observation_id=cap,order_identity_id=order,
            expected_leg_count=1,expected_claim_count=0,broker_status="Submitted",
            order_type="LMT",side="BUY",time_in_force="DAY",relationship_state="NONE",
            origin_classification="UNATTRIBUTED",broker_client_id=2,broker_session_order_id=7)

        # The same numbers in another session do not provide a binding.
        with pytest.raises(DBAPIError, match="fk_boo_alias_binding") as err:
            async with c.begin_nested():
                await observation(c,s,"ORDER_STATE",session,**values)
        assert getattr(err.value.orig,"sqlstate",None) == "23503"

        # Missing alias is unknown, not inferred from the other session.
        unknown = dict(values,broker_client_id=None,broker_session_order_id=None)
        st = await observation(c,s,"ORDER_STATE",session,**unknown)
        await leg(c,s,session,st,order,inst)
        await seal(c,st)
        await seal(c,cap)

        # Registering an alias with a verification claim must fail.
        with pytest.raises(DBAPIError) as err:
            async with c.begin_nested():
                await c.execute(text("""
                    INSERT INTO brokerage_session_order_aliases
                      (id,organization_id,brokerage_account_id,session_generation_id,
                       order_identity_id,evidence_batch_id,broker_client_id,broker_session_order_id,
                       first_observed_at,recorded_at,verified)
                    VALUES (:i,:o,:a,:ses,:ord,:b,2,7,'2026-01-01 00:00:00+00',now(),true)
                """),dict(s,i=uuid4(),ses=session,ord=order))
        assert getattr(err.value.orig,"sqlstate",None) == "23514"

        # A session in another account cannot bind to this account's order.
        foreign_account = await account(c,s["o"],b"x"*32)
        foreign_source = await source(c,s["o"],foreign_account)
        foreign_batch = await batch(c,s["o"],foreign_account,foreign_source)
        foreign = dict(o=s["o"],a=foreign_account,b=foreign_batch)
        foreign_session = uuid4()
        await register_session(c,foreign,foreign_session)
        with pytest.raises(DBAPIError, match="fk_bsa_identity") as err:
            async with c.begin_nested():
                await register_alias(c,foreign,foreign_session,order)
        assert getattr(err.value.orig,"sqlstate",None) == "23503"

        # Once the correct binding exists, a direct observation is accepted.
        await register_alias(c,s,session,order)
        cap2 = await capture(c,s,session)
        values["parent_observation_id"] = cap2
        st2 = await observation(c,s,"ORDER_STATE",session,**values)
        await leg(c,s,session,st2,order,inst)
        await seal(c,st2)
        await seal(c,cap2)


@pytest.mark.asyncio
async def test_ops49_alias_first_observed_chronology(ledger):
    engine, s = ledger
    async with engine.begin() as c:
        session = uuid4()
        await register_session(c,s,session)
        order = await identity(c,s)
        inst = await instrument(c)

        async def insert_alias(first_observed):
            await c.execute(text("""
                INSERT INTO brokerage_session_order_aliases
                    (id,organization_id,brokerage_account_id,session_generation_id,
                     order_identity_id,evidence_batch_id,broker_client_id,broker_session_order_id,
                     first_observed_at,recorded_at)
                VALUES (:i,:o,:a,:ses,:ord,:b,2,7,:first,now())
            """),dict(s,i=uuid4(),ses=session,ord=order,first=first_observed))

        with pytest.raises(DBAPIError, match="alias predates session generation"):
            async with c.begin_nested():
                await insert_alias(datetime(2025,12,31,tzinfo=timezone.utc))
        await insert_alias(datetime(2026,1,2,tzinfo=timezone.utc))
        cap = await capture(c,s,session)
        # The capture was observed January 1; its alias cannot first appear January 2.
        with pytest.raises(DBAPIError, match="alias first observed after order state"):
            async with c.begin_nested():
                await state(c,s,session,cap,order)
        # Unknown aliases remain representable.
        st = await state(c,s,session,cap,order,broker_client_id=None,broker_session_order_id=None)
        await leg(c,s,session,st,order,inst)
        await seal(c,st)
        await seal(c,cap)


@pytest.mark.asyncio
async def test_ops49_concurrent_conflicting_alias_bindings(ledger):
    engine, s = ledger
    session = uuid4()
    async with engine.begin() as c:
        await register_session(c,s,session)
        first = await identity(c,s,1)
        second = await identity(c,s,2)
    ready = asyncio.Event()
    count = 0

    async def contender(order):
        nonlocal count
        try:
            async with engine.begin() as c:
                count += 1
                if count == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(),5)
                await register_alias(c,s,session,order,ignore_conflict=False)
            return True
        except DBAPIError as exc:
            assert getattr(exc.orig,"sqlstate",None) == "23505"
            return False

    assert sorted(await asyncio.wait_for(
        asyncio.gather(contender(first),contender(second)),15
    )) == [False,True]
    async with engine.begin() as c:
        rows = (await c.execute(text("""
            SELECT order_identity_id,verified FROM brokerage_session_order_aliases
             WHERE session_generation_id=:session AND broker_client_id=2
               AND broker_session_order_id=7
        """),dict(session=session))).all()
        assert len(rows) == 1
        assert rows[0].order_identity_id in (first,second)
        assert rows[0].verified is False


@pytest.mark.asyncio
async def test_ops49_capture_and_multileg(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        session=uuid4()
        o=await identity(c,s)
        inst=await instrument(c)
        cap=await capture(c,s,session)
        st=await state(c,s,session,cap,o,expected_leg_count=2)
        await leg(c,s,session,st,o,inst)
        await rejected(c,"UPDATE brokerage_order_observations SET sealed=true WHERE id=:i",dict(i=st))
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await leg(c,s,session,st,o,inst,index=1,ratio=0)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await leg(c,s,session,st,o,inst,index=0)
        await leg(c,s,session,st,o,inst,index=1)
        await seal(c,st)
        await seal(c,cap)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await leg(c,s,session,st,o,inst,index=2)
        await run(c,s,session,cap)
        for flag in ("history_verified","full_orders_verified","balances_verified","execution_authorized","orders_match"):
            with pytest.raises(DBAPIError):
                async with c.begin_nested():
                    await run(c,s,session,cap,**{flag:True})
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await run(c,s,session,cap,diagnostic_status="CLEAN")

@pytest.mark.asyncio
async def test_ops49_concurrent_permanent_identity(ledger):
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
                await identity(c,s)
            return True
        except DBAPIError as exc:
            assert getattr(exc.orig,"sqlstate",None)=="23505"
            return False
    assert sorted(await asyncio.wait_for(asyncio.gather(contender(),contender()),15))==[False,True]

@pytest.mark.asyncio
async def test_ops49_unsealed_commit_and_concurrent_late_state(ledger):
    engine,s=ledger
    session=uuid4()
    with pytest.raises(DBAPIError, match="unsealed observation at commit"):
        async with engine.begin() as c:
            await capture(c,s,session,0)
    async with engine.begin() as c:
        o=await identity(c,s)
        cap=await capture(c,s,session,0)
        async with engine.begin() as rival:
            with pytest.raises(DBAPIError):
                async with rival.begin_nested():
                    await state(rival,s,session,cap,o,broker_client_id=None,broker_session_order_id=None)
        await seal(c,cap)
    async with engine.begin() as c:
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await state(c,s,session,cap,o)
        assert (await c.execute(text("SELECT count(*) FROM brokerage_order_observations"))).scalar_one()==1

@pytest.mark.asyncio
async def test_ops49_capture_visibility_and_late_child_across_transactions(ledger):
    """A capture is invisible until its complete sealed structure commits."""
    engine, s = ledger
    session = uuid4()
    ready = asyncio.Event()
    observed = asyncio.Event()
    committed = asyncio.Event()
    shared = {}

    async def writer():
        async with engine.begin() as c:
            order = await identity(c, s)
            inst = await instrument(c)
            cap = await capture(c, s, session)
            st = await state(c, s, session, cap, order)
            await leg(c, s, session, st, order, inst)
            shared.update(order=order, cap=cap, state=st)
            ready.set()
            await asyncio.wait_for(observed.wait(), 10)
            await seal(c, st)
            await seal(c, cap)
        committed.set()

    async def reader():
        await asyncio.wait_for(ready.wait(), 10)
        async with engine.begin() as c:
            before = (await c.execute(text(
                "SELECT count(*) FROM brokerage_order_observations WHERE id=:i"
            ), dict(i=shared["cap"]))).scalar_one()
            assert before == 0
            observed.set()
            await asyncio.wait_for(committed.wait(), 10)
            rows = (await c.execute(text(
                "SELECT record_kind, sealed FROM brokerage_order_observations "
                "WHERE id IN (:cap, :st) OR parent_observation_id=:st"
            ), dict(cap=shared["cap"], st=shared["state"]))).all()
            assert sorted(rows) == [("CAPTURE", True), ("ORDER_LEG", True), ("ORDER_STATE", True)]
            with pytest.raises(DBAPIError, match="invalid observation parent"):
                async with c.begin_nested():
                    await state(c, s, session, shared["cap"], shared["order"],
                                broker_session_order_id=8)
            count = (await c.execute(text(
                "SELECT count(*) FROM brokerage_order_observations WHERE parent_observation_id=:cap"
            ), dict(cap=shared["cap"]))).scalar_one()
            assert count == 1

    await asyncio.wait_for(asyncio.gather(writer(), reader()), 30)


@pytest.mark.asyncio
async def test_ops49_parent_graph_and_session_aliases(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        session=uuid4()
        a=await identity(c,s,1)
        b=await identity(c,s,2)
        inst=await instrument(c)
        cap=await capture(c,s,session,2)
        st=await state(c,s,session,cap,a,relationship_state="RESOLVED",parent_order_identity_id=b)
        await leg(c,s,session,st,a,inst)
        await seal(c,st)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await state(c,s,session,cap,b)
        st2=await state(c,s,session,cap,b,broker_session_order_id=8,relationship_state="RESOLVED",parent_order_identity_id=a)
        await leg(c,s,session,st2,b,inst)
        await seal(c,st2)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await seal(c,cap)
        # Roll back the impossible capture rather than commit unsealed evidence.
        await c.rollback()
    async with engine.begin() as c:
        a=await identity(c,s,1)
        inst=await instrument(c)
        for session in (uuid4(),uuid4()):
            cap=await capture(c,s,session)
            st=await state(c,s,session,cap,a)
            await leg(c,s,session,st,a,inst)
            await seal(c,st)
            await seal(c,cap)

@pytest.mark.asyncio
async def test_ops49_oms_mapping_claim_scope_and_attempts(ledger):
    """OMS mappings are tenant-scoped, paper-only, and remain unverified claims."""
    engine, s = ledger
    async with engine.begin() as c:
        async def oms_order(org, environment):
            intent, order, correlation = uuid4(), uuid4(), uuid4()
            await c.execute(text("""
                INSERT INTO trade_intents
                    (id,organization_id,source,execution_mode,environment,asset_class,
                     symbol_display,side,quantity,order_type,idempotency_key,correlation_id)
                VALUES (:i,:o,'manual','manual',:env,'equity','TEST','buy',1,
                        'limit',:key,:corr)
            """), dict(i=intent, o=org, env=environment, key=str(intent), corr=correlation))
            await c.execute(text("""
                INSERT INTO oms_orders
                    (id,organization_id,intent_id,environment,symbol_display,asset_class,
                     side,order_type,quantity,correlation_id,updated_at)
                VALUES (:i,:o,:intent,:env,'TEST','equity','buy','limit',1,:corr,now())
            """), dict(i=order, o=org, intent=intent, env=environment, corr=correlation))
            return order

        async def attempt(order):
            ident = uuid4()
            await c.execute(text("""
                INSERT INTO oms_order_attempts
                    (id,order_id,attempt_number,client_order_id)
                VALUES (:i,:order,1,:client)
            """), dict(i=ident, order=order, client=str(ident)))
            return ident

        foreign_org = uuid4()
        await c.execute(text(
            "INSERT INTO organizations (id,name,kind) VALUES (:i,'foreign fixture','team')"
        ), dict(i=foreign_org))
        good = await oms_order(s["o"], "paper")
        other = await oms_order(s["o"], "paper")
        live = await oms_order(s["o"], "live")
        foreign = await oms_order(foreign_org, "paper")
        good_attempt = await attempt(good)
        other_attempt = await attempt(other)
    # Commit the OMS fixtures so a rival transaction can see and lock them.
    async with engine.begin() as c:
        session = uuid4()
        identity_id = await identity(c, s)
        inst = await instrument(c)
        cap = await capture(c, s, session)
        st = await state(c, s, session, cap, identity_id, expected_claim_count=2)
        await leg(c, s, session, st, identity_id, inst)

        async def claim(order, attempt_id=None, **extra):
            return await observation(
                c, s, "OMS_MAPPING_CLAIM", session, parent_observation_id=st,
                order_identity_id=identity_id, oms_order_id=order,
                oms_attempt_id=attempt_id, sealed=True, **extra
            )

        for order, attempt_id, message in (
            (foreign, None, "invalid OMS claim scope"),
            (live, None, "invalid OMS claim scope"),
            (good, other_attempt, "invalid attempt claim"),
            (uuid4(), None, "invalid OMS claim scope"),
            (good, uuid4(), "invalid attempt claim"),
        ):
            with pytest.raises(DBAPIError, match=message):
                async with c.begin_nested():
                    await claim(order, attempt_id)

        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await claim(good, good_attempt, verified=True)
        with pytest.raises(DBAPIError, match="OMS snapshot is database populated"):
            async with c.begin_nested():
                await claim(good, good_attempt, oms_snapshot_organization_id=s["o"])
        await claim(good)
        await claim(good, good_attempt)
        await seal(c, st)
        await seal(c, cap)
        # Share locks protect the observed OMS fields until this capture commits.
        async with engine.begin() as rival:
            await rival.execute(text("SET LOCAL lock_timeout='500ms'"))
            for statement, params in (
                ("UPDATE oms_orders SET environment='live' WHERE id=:id",dict(id=good)),
                ("UPDATE oms_order_attempts SET order_id=:other, attempt_number=2 WHERE id=:id",
                 dict(other=other,id=good_attempt)),
            ):
                with pytest.raises(DBAPIError) as err:
                    async with rival.begin_nested():
                        await rival.execute(text(statement),params)
                assert getattr(err.value.orig,"sqlstate",None)=="55P03"
        claims = (await c.execute(text("""
            SELECT oms_order_id, oms_attempt_id, verified
              FROM brokerage_order_observations
             WHERE parent_observation_id=:state AND record_kind='OMS_MAPPING_CLAIM'
        """), dict(state=st))).all()
        assert len(claims) == 2
        assert {(row.oms_order_id, row.oms_attempt_id, row.verified) for row in claims} == {
            (good, None, False), (good, good_attempt, False)
        }



    # Legacy OMS rows are mutable. The claim records what the database saw at
    # insertion time, not the mutable row's current identity or authorization.
    async with engine.begin() as c:
        await c.execute(text("""
            UPDATE oms_orders SET organization_id=:org, environment='live'
             WHERE id=:id
        """),dict(org=foreign_org,id=good))
        await c.execute(text("""
            UPDATE oms_order_attempts SET order_id=:other, attempt_number=2
             WHERE id=:id
        """),dict(other=other,id=good_attempt))
        rows = (await c.execute(text("""
            SELECT x.oms_attempt_id,x.oms_snapshot_organization_id,
                   x.oms_snapshot_environment,x.oms_snapshot_attempt_order_id,x.verified,
                   o.organization_id AS current_org,o.environment AS current_environment,
                   a.order_id AS current_attempt_order
              FROM brokerage_order_observations x
              JOIN oms_orders o ON o.id=x.oms_order_id
              LEFT JOIN oms_order_attempts a ON a.id=x.oms_attempt_id
             WHERE x.parent_observation_id=:state AND x.record_kind='OMS_MAPPING_CLAIM'
        """),dict(state=st))).all()
        assert len(rows)==2
        for row in rows:
            assert row.oms_snapshot_organization_id==s["o"]
            assert row.oms_snapshot_environment=="paper"
            assert row.verified is False
            assert row.current_org==foreign_org and row.current_environment=="live"
            if row.oms_attempt_id is None:
                assert row.oms_snapshot_attempt_order_id is None
            else:
                assert row.oms_snapshot_attempt_order_id==good
                assert row.current_attempt_order==other

        # A new claim cannot rely on the old snapshot after the OMS row moves.
        with pytest.raises(DBAPIError, match="invalid OMS claim scope"):
            async with c.begin_nested():
                next_session=uuid4()
                next_cap=await capture(c,s,next_session)
                next_state=await state(c,s,next_session,next_cap,identity_id,expected_claim_count=1)
                await observation(c,s,"OMS_MAPPING_CLAIM",next_session,
                    parent_observation_id=next_state,order_identity_id=identity_id,
                    oms_order_id=good,oms_attempt_id=good_attempt,sealed=True)


@pytest.mark.asyncio
async def test_ops49_scope_and_financial_link(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        session=uuid4()
        o=await identity(c,s)
        inst=await instrument(c)
        cap=await capture(c,s,session)
        st=await state(c,s,session,cap,o,expected_claim_count=1)
        await leg(c,s,session,st,o,inst)
        org=uuid4()
        await c.execute(text("INSERT INTO organizations (id,name,kind) VALUES (:o,'fixture2','team')"),dict(o=org))
        a=await account(c,org,b"x"*32)
        src=await source(c,org,a)
        b=await batch(c,org,a,src)
        foreign=dict(o=org,a=a,b=b)
        bad=await event(c,foreign)
        await movement(c,foreign,bad)
        await seal48(c,"brokerage_account_events",bad)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await observation(c,s,"EXECUTION_LINK_CLAIM",session,parent_observation_id=st,order_identity_id=o,linked_financial_event_id=bad,sealed=True)
        good=await event(c,s)
        await movement(c,s,good)
        await seal48(c,"brokerage_account_events",good)
        await observation(c,s,"EXECUTION_LINK_CLAIM",session,parent_observation_id=st,order_identity_id=o,linked_financial_event_id=good,sealed=True)
        await seal(c,st)
        await seal(c,cap)
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await run(c,foreign,session,cap)
        assert (await c.execute(text("SELECT count(*) FROM brokerage_event_movements"))).scalar_one()==2

@pytest.mark.asyncio
async def test_ops49_immutable_shadow_and_downgrade(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        session=uuid4()
        o=await identity(c,s)
        cap=await capture(c,s,session,0)
        await register_alias(c,s,session,o)
        await seal(c,cap)
        await run(c,s,session,cap)
        # Flush deferred seal checks so TRUNCATE reaches the immutability trigger.
        await c.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        for table in model.TABLES:
            for sql in (f"UPDATE {table.name} SET id=id",f"DELETE FROM {table.name}",f"TRUNCATE {table.name} CASCADE"):
                with pytest.raises(DBAPIError) as err:
                    async with c.begin_nested():
                        await c.execute(text(sql))
                assert getattr(err.value.orig,"sqlstate",None)=="55000"
        await c.execute(text("CREATE TEMP TABLE brokerage_order_observations AS SELECT * FROM public.brokerage_order_observations"))
        await c.execute(text("UPDATE pg_temp.brokerage_order_observations SET sealed=false"))
        with pytest.raises(DBAPIError):
            async with c.begin_nested():
                await c.execute(text("""INSERT INTO public.brokerage_order_observations
                  (id,organization_id,brokerage_account_id,evidence_batch_id,order_identity_id,parent_observation_id,record_kind,session_generation_id,broker_status,order_type,side,time_in_force,relationship_state,origin_classification,expected_leg_count,expected_claim_count,observed_at,recorded_at,source_row_sha256,normalized_sha256,schema_version)
                  VALUES (:i,:o,:a,:b,:ord,:cap,'ORDER_STATE',:ses,'Submitted','LMT','BUY','DAY','NONE','UNATTRIBUTED',1,0,'2026-01-01 00:00:00+00',now(),:d,:d,1)"""),dict(s,i=uuid4(),ord=o,cap=cap,ses=session,d=b"z"*32))
        await c.execute(text("DROP TABLE pg_temp.brokerage_order_observations"))
        with pytest.raises(DBAPIError) as err:
            async with c.begin_nested():
                await c.run_sync(chain,"0048",True)
        assert "refuse populated order evidence downgrade" in str(err.value)

@pytest.mark.asyncio
async def test_ops49_numeric_and_unknown(ledger):
    engine,s=ledger
    async with engine.begin() as c:
        session=uuid4()
        o=await identity(c,s)
        cap=await capture(c,s,session)
        for value in ("NaN","Infinity","-Infinity","0.0000000000001","1000000000000000000000000"):
            with pytest.raises(DBAPIError):
                async with c.begin_nested():
                    await state(c,s,session,cap,o,total_quantity=None,filled_quantity=None,remaining_quantity=None,limit_price=__import__("decimal").Decimal(value))
        inst=await instrument(c)
        st=await state(c,s,session,cap,o,total_quantity=None,filled_quantity=None,remaining_quantity=None)
        await leg(c,s,session,st,o,inst)
        await seal(c,st)
        await seal(c,cap)
        await run(c,s,session,cap)
