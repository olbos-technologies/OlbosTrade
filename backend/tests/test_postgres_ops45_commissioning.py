"""Real PostgreSQL isolation and integrated diagnostics, disposable test DB only."""
import os
from uuid import uuid4
from decimal import Decimal
from types import SimpleNamespace as N
from unittest.mock import AsyncMock, Mock
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.exc import DBAPIError
from app.services.paper_commissioning_evidence import read_only_scoped_fills
from app.broker.paper_commissioning import CommissioningRejected, PaperCommissioningClient

@pytest.mark.asyncio
async def test_ops45_postgres_scoped_read_and_diagnostic():
    url=os.getenv("OLBOS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("disposable PostgreSQL required")
    if not url.startswith("postgresql+asyncpg://"):
        pytest.fail("PostgreSQL asyncpg required")
    engine=create_async_engine(url)
    schema="ops45_"+uuid4().hex
    uid,org,other_uid,other_org=uuid4(),uuid4(),uuid4(),uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            await conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            await conn.execute(text("CREATE TABLE organizations (id uuid PRIMARY KEY, kind text, personal_for_user_id uuid)"))
            await conn.execute(text("CREATE TABLE organization_members (organization_id uuid,user_id uuid,role text)"))
            await conn.execute(text("CREATE TABLE broker_execution_fills (organization_id uuid,broker text,broker_account_id text,contract_id text,signed_filled_quantity integer,broker_execution_id text)"))
            for u,o in ((uid,org),(other_uid,other_org)):
                await conn.execute(text("INSERT INTO organizations VALUES (:o,'personal',:u)"),dict(o=o,u=u))
                await conn.execute(text("INSERT INTO organization_members VALUES (:o,:u,'owner')"),dict(o=o,u=u))
            for o,broker,account,qty,eid in ((org,"ibkr","DU123",2,"a"),(org,"ibkr","DU123",-1,"b"),
                    (other_org,"ibkr","DU123",99,"c"),(org,"ibkr","DU999",98,"d"),(org,"alpaca","DU123",97,"e")):
                await conn.execute(text("INSERT INTO broker_execution_fills VALUES (:o,:b,:a,'7',:q,:e)"),
                                   dict(o=o,b=broker,a=account,q=qty,e=eid))
        async with engine.connect() as conn:
            await conn.execute(text(f'SET search_path TO "{schema}"'))
            await conn.commit()
            scope=dict(authenticated_user_id=uid,organization_id=org,account="DU123")
            observed=await read_only_scoped_fills(conn,**scope)
            assert observed.positions=={7:Decimal(1)}
            assert observed.open_orders is None and not observed.history_verified
            with pytest.raises(CommissioningRejected):
                await read_only_scoped_fills(conn,**(scope|dict(organization_id=other_org)))
            with pytest.raises(CommissioningRejected):
                await read_only_scoped_fills(conn,**(scope|dict(authenticated_user_id=other_uid)))
            # Verify actual PostgreSQL denies writes within equivalent mode.
            with pytest.raises(DBAPIError) as err:
                async with conn.begin():
                    await conn.execute(text("SET TRANSACTION READ ONLY"))
                    await conn.execute(text("DELETE FROM broker_execution_fills"))
            assert getattr(err.value.orig,"sqlstate",None)=="25006"
            # Integrated adapter with real SQL and synthetic vendor wrapper.
            from ib_insync import IB
            ib=IB()
            ib.isConnected=Mock(return_value=False)
            ib.managedAccounts=Mock(return_value=["DU123"])
            async def connected(**kwargs):
                ib.isConnected.return_value=True
                ib.connectedEvent.emit()
            ib.connectAsync=AsyncMock(side_effect=connected)
            ib.disconnect=Mock()
            ib.reqPositionsAsync=AsyncMock(return_value=[N(account="DU123",contract=N(conId=7),position=1)])
            ib.reqAllOpenOrdersAsync=AsyncMock(return_value=[])
            ib.client.getReqId=Mock(return_value=51)
            ib.client.cancelAccountSummary=Mock()
            def summary(rid, group, tags):
                for tag in tags.split(","):
                    ib.wrapper.accountSummary(rid,"DU123",tag,"100","USD")
                ib.wrapper.accountSummaryEnd(rid)
            ib.client.reqAccountSummary=Mock(side_effect=summary)
            client=PaperCommissioningClient(ib,expected_account="DU123",trading_mode="paper",
                                           execution_enabled=False,auth_enabled=True)
            await client.connect()
            result=await client.diagnose_from_ledger(connection=conn,authenticated_user_id=uid,expected_organization=org)
            assert result.available and result.positions_match and result.balances_available
            assert not result.open_orders_match and not result.full_orders_verified
            assert not result.execution_authorized and not result.history_verified
            result=await client.diagnose_from_ledger(connection=conn,authenticated_user_id=other_uid,expected_organization=org)
            assert not result.available
            ib.disconnect.assert_called_once()
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()
