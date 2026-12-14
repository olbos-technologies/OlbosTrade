"""Synthetic tests for read-only scoped evidence; no DB or broker connection."""
import uuid
from decimal import Decimal
from types import SimpleNamespace as N
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock
from app.broker.paper_commissioning import CommissioningRejected
from app.services.paper_commissioning_evidence import read_scoped_fills, balance_values, order_attributes

ORG=uuid.UUID(int=1)
UID=uuid.UUID(int=2)

class EvidenceTests(IsolatedAsyncioTestCase):
    async def test_scoped_query_and_aggregation(self):
        rows=[dict(owner_id=ORG,contract_id="7",signed_filled_quantity=2,broker_execution_id="a"),
              dict(owner_id=ORG,contract_id="7",signed_filled_quantity=-1,broker_execution_id="b")]
        conn=N(execute=AsyncMock(return_value=Mock(mappings=Mock(return_value=Mock(all=Mock(return_value=rows))))))
        result=await read_scoped_fills(conn,authenticated_user_id=UID,organization_id=ORG,account="DU123")
        self.assertEqual(result.positions,{7:Decimal(1)})
        self.assertIsNone(result.open_orders)
        self.assertFalse(result.history_verified)
        statement,params=conn.execute.call_args.args
        self.assertEqual(params,dict(org=ORG,uid=UID,account="DU123"))
        for fragment in ("f.organization_id = o.id","f.broker_account_id = :account","m.user_id = :uid","o.personal_for_user_id = :uid"):
            self.assertIn(fragment,str(statement))

    async def test_no_owner_rejected(self):
        conn=N(execute=AsyncMock(return_value=Mock(mappings=Mock(return_value=Mock(all=Mock(return_value=[]))))))
        with self.assertRaises(CommissioningRejected):
            await read_scoped_fills(conn,authenticated_user_id=UID,organization_id=ORG,account="DU123")

    def test_balances(self):
        rows=[N(account="DU123",tag=t,currency="USD",value="100") for t in ("NetLiquidation","TotalCashValue","BuyingPower")]
        self.assertEqual(len(balance_values(rows,"DU123")),3)
        for bad in (rows[:-1],rows+[rows[0]], [N(account="DU999",tag="NetLiquidation",currency="USD",value="1")]):
            with self.assertRaises(CommissioningRejected):
                balance_values(bad,"DU123")

    def test_order_attributes_detect_economic_drift(self):
        order=N(account="DU123",permId=9,action="BUY",orderType="LMT",tif="DAY",parentId=0,
                ocaGroup="",conditions=[],algoStrategy="",totalQuantity=2,lmtPrice=100,
                outsideRth=False,transmit=True)
        row=N(order=order,contract=N(conId=7,secType="STK"),orderStatus=N(filled=0,remaining=2,status="Submitted"))
        before=order_attributes([row],"DU123")
        order.lmtPrice=101
        self.assertNotEqual(before,order_attributes([row],"DU123"))
        order.parentId=1
        with self.assertRaises(CommissioningRejected):
            order_attributes([row],"DU123")


    async def test_actual_vendor_wrapper_summary_contract(self):
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        ib = IB()
        ib.client.getReqId = Mock(return_value=41)
        ib.client.cancelAccountSummary = Mock()
        original = ib.wrapper.accountSummary
        # Real wrapper methods, synthetic callbacks, no socket.
        def request(rid, group, tags):
            ib.wrapper.accountSummary(40,"DU123","NetLiquidation","999","USD")
            for tag in tags.split(","):
                ib.wrapper.accountSummary(rid,"DU123",tag,"100","USD")
            ib.wrapper.accountSummaryEnd(rid)
        ib.client.reqAccountSummary = Mock(side_effect=request)
        balances = await fresh_summary(ib,"DU123")
        self.assertEqual(balances["NetLiquidation"],Decimal(100))
        self.assertEqual(ib.wrapper.accountSummary,original)
        ib.client.cancelAccountSummary.assert_called_once_with(41)

    def test_authoritative_order_evidence_required(self):
        from app.services.paper_commissioning_evidence import require_authoritative_orders
        with self.assertRaises(CommissioningRejected):
            require_authoritative_orders(None)

    async def test_summary_timeout_and_cancel_cleanup(self):
        import asyncio
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        for cancel in (False, True):
            ib = IB()
            ib.client.getReqId = Mock(return_value=41)
            ib.client.cancelAccountSummary = Mock()
            started = asyncio.Event()
            ib.client.reqAccountSummary = Mock(side_effect=lambda *args: started.set())
            original = ib.wrapper.accountSummary
            if cancel:
                task = asyncio.create_task(fresh_summary(ib, "DU123"))
                await started.wait()
                with self.assertRaises(CommissioningRejected):
                    await fresh_summary(ib, "DU123")
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            else:
                with self.assertRaises(asyncio.TimeoutError):
                    await asyncio.wait_for(fresh_summary(ib, "DU123"), .05)
            self.assertEqual(ib.wrapper.accountSummary, original)
            ib.client.cancelAccountSummary.assert_called_once_with(41)
            for mapping in (ib.wrapper._futures, ib.wrapper._results, ib.wrapper._reqId2Contract):
                self.assertNotIn(41, mapping)
            self.assertFalse(ib.wrapper._olbos_summary_active)

    async def test_summary_transport_failure_cleanup(self):
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        ib = IB()
        ib.client.getReqId = Mock(return_value=41)
        ib.client.reqAccountSummary = Mock(side_effect=OSError("synthetic"))
        ib.client.cancelAccountSummary = Mock(side_effect=OSError("synthetic"))
        original = ib.wrapper.accountSummary
        with self.assertRaises(OSError):
            await fresh_summary(ib, "DU123")
        self.assertEqual(ib.wrapper.accountSummary, original)
        self.assertFalse(ib.wrapper._olbos_summary_active)
        for mapping in (ib.wrapper._futures, ib.wrapper._results, ib.wrapper._reqId2Contract):
            self.assertNotIn(41, mapping)

    async def test_summary_cancel_preserved_when_cleanup_raises(self):
        import asyncio
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        ib=IB()
        ib.client.getReqId=Mock(return_value=41)
        ib.client.cancelAccountSummary=Mock(side_effect=OSError("synthetic"))
        started=asyncio.Event()
        ib.client.reqAccountSummary=Mock(side_effect=lambda *args:started.set())
        original=ib.wrapper.accountSummary
        task=asyncio.create_task(fresh_summary(ib,"DU123"))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(ib.wrapper.accountSummary,original)
        self.assertFalse(ib.wrapper._olbos_summary_active)
        for mapping in (ib.wrapper._futures,ib.wrapper._results,ib.wrapper._reqId2Contract):
            self.assertNotIn(41,mapping)

    def test_ledger_observation_immutable(self):
        from app.services.paper_commissioning_evidence import LedgerObservation
        positions={7:Decimal(2)}
        obs=LedgerObservation("DU123",ORG,positions,100.0)
        positions[7]=Decimal(9)
        self.assertEqual(obs.positions,{7:Decimal(2)})
        with self.assertRaises(TypeError):
            obs.positions[7]=Decimal(3)

    async def test_summary_requires_matching_end_callback(self):
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        ib=IB()
        ib.client.getReqId=Mock(return_value=41)
        ib.client.cancelAccountSummary=Mock()
        original_end=ib.wrapper.accountSummaryEnd
        def request(rid,group,tags):
            for tag in tags.split(","):
                ib.wrapper.accountSummary(rid,"DU123",tag,"100","USD")
            ib.wrapper._futures[rid].set_result([])
        ib.client.reqAccountSummary=Mock(side_effect=request)
        with self.assertRaisesRegex(CommissioningRejected,"summary_completion_unverified"):
            await fresh_summary(ib,"DU123")
        self.assertEqual(ib.wrapper.accountSummaryEnd,original_end)

    async def test_summary_reused_request_id_rejected(self):
        from ib_insync import IB
        from app.services.paper_commissioning_evidence import fresh_summary
        ib=IB()
        ib.client.getReqId=Mock(return_value=41)
        ib.client.cancelAccountSummary=Mock()
        def request(rid,group,tags):
            for tag in tags.split(","):
                ib.wrapper.accountSummary(rid,"DU123",tag,"100","USD")
            ib.wrapper.accountSummaryEnd(rid)
        ib.client.reqAccountSummary=Mock(side_effect=request)
        await fresh_summary(ib,"DU123")
        with self.assertRaisesRegex(CommissioningRejected,"summary_request_id_reused_or_invalid"):
            await fresh_summary(ib,"DU123")
        ib.client.reqAccountSummary.assert_called_once()
