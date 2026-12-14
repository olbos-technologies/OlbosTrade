"""Synthetic only; no network, broker, scheduler or DB."""
import asyncio
import time
import uuid
from decimal import Decimal
from types import SimpleNamespace as N
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock
from app.broker.paper_commissioning import PaperCommissioningClient, CommissioningRejected, reconcile, ScopedEvidence


def session():
    from eventkit import Event
    s = N(connectedEvent=Event(), disconnectedEvent=Event(), isConnected=Mock(return_value=False), managedAccounts=Mock(return_value=["DU123"]),
             connectAsync=AsyncMock(), disconnect=Mock(),
             reqPositionsAsync=AsyncMock(return_value=[
                 N(account="DU123", contract=N(conId=7), position=2)]),
             reqAllOpenOrdersAsync=AsyncMock(return_value=[N(order=N(account="DU123", permId=9))]))
    async def connected(**kwargs):
        s.isConnected.return_value=True
        s.connectedEvent.emit()
    s.connectAsync.side_effect=connected
    return s


def client(s, **overrides):
    return PaperCommissioningClient(s, **dict(expected_account="DU123", trading_mode="paper",
                                              execution_enabled=False, auth_enabled=True, **{} ) | overrides)


ORG = uuid.UUID(int=1)

def evidence(positions, orders, **overrides):
    return ScopedEvidence(**(dict(account="DU123", organization_id=ORG,
        observed_monotonic=time.monotonic(), positions=positions, open_orders=orders) | overrides))

async def diagnose(c, positions, orders):
    return await c.diagnose(evidence=evidence(positions,orders), expected_organization=ORG)


class CommissioningTests(IsolatedAsyncioTestCase):
    async def test_readonly_connect_and_diagnostic(self):
        s = session()
        c = client(s)
        await c.connect()
        s.connectAsync.assert_awaited_once_with(host="ibkr-gateway", port=4004, clientId=2,
                                               readonly=True, account="DU123", timeout=5,
                                               raiseSyncErrors=True)
        result = await diagnose(c, {7: Decimal(2)}, {9})
        self.assertTrue(result.available and result.positions_match and result.open_orders_match)
        self.assertFalse(result.history_verified or result.execution_authorized)
        for name in ("ib", "place_order", "place_equity_order", "cancel_all_open_orders",
                     "cancel_orders_by_id", "cancel_open_orders", "placeOrder", "cancelOrder"):
            self.assertFalse(hasattr(c, name))

    async def test_unsafe_settings(self):
        for overrides in ({"execution_enabled": True}, {"auth_enabled": False},
                          {"trading_mode": "live"}, {"expected_account": "U123"}):
            s = session()
            with self.assertRaises(CommissioningRejected):
                client(s, **overrides)
            s.connectAsync.assert_not_awaited()

    async def test_identity_mismatch_disconnects(self):
        for accounts in ([], ["DU999"], ["DU123", "DU999"], ["U123"]):
            s = session()
            s.managedAccounts.return_value = accounts
            with self.assertRaises(CommissioningRejected):
                await client(s).connect()
            s.disconnect.assert_called_once()
            s.reqPositionsAsync.assert_not_awaited()

    async def test_unavailable_not_flat(self):
        for rows in (None, [N(account="DU999", contract=N(conId=7), position=2)],
                     [N(account="DU123", contract=N(conId=7), position="NaN")]):
            s = session()
            s.reqPositionsAsync.return_value = rows
            c = client(s)
            await c.connect()
            result = await diagnose(c, {}, set())
            self.assertFalse(result.available or result.positions_match or result.execution_authorized)
            s.disconnect.assert_called_once()

    async def test_timeout_and_drift(self):
        s = session()
        async def slow():
            await asyncio.sleep(1)
        s.reqPositionsAsync.side_effect = slow
        s.isConnected.return_value=True
        result = await reconcile(s, expected_account="DU123", ledger_positions={},
                                 ledger_open_orders=set(), timeout=.01)
        self.assertFalse(result.available)
        s = session()
        c = client(s)
        await c.connect()
        s.managedAccounts.side_effect = [["DU123"], ["DU999"]]
        result = await diagnose(c, {}, set())
        self.assertFalse(result.available)
        s.reqAllOpenOrdersAsync.assert_not_awaited()

    async def test_disagreement_and_missing_ledger(self):
        s = session()
        c = client(s)
        await c.connect()
        result = await diagnose(c, {}, set())
        self.assertTrue(result.available)
        self.assertFalse(result.positions_match or result.open_orders_match or result.execution_authorized)
        result = await diagnose(c, None, set())
        self.assertFalse(result.available)

    async def test_scope_and_staleness(self):
        for ev in (evidence({}, set(), account="DU999"),
                   evidence({}, set(), organization_id=uuid.UUID(int=2)),
                   evidence({}, set(), observed_monotonic=time.monotonic()-31),
                   evidence({}, set(), observed_monotonic=time.monotonic()+10)):
            s = session()
            c = client(s)
            await c.connect()
            result = await c.diagnose(evidence=ev, expected_organization=ORG)
            self.assertFalse(result.available)
            s.reqPositionsAsync.assert_not_awaited()
            s.disconnect.assert_called_once()

    async def test_session_required_and_disconnect(self):
        s = session()
        c = client(s)
        self.assertFalse((await diagnose(c, {}, set())).available)
        s.reqPositionsAsync.assert_not_awaited()
        await c.connect()
        c.disconnect()
        self.assertFalse((await diagnose(c, {}, set())).available)

    async def test_cancelled_read_disconnects(self):
        s = session()
        c = client(s)
        await c.connect()
        started = asyncio.Event()
        async def slow():
            started.set()
            await asyncio.sleep(10)
        s.reqPositionsAsync.side_effect = slow
        task = asyncio.create_task(diagnose(c, {}, set()))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        s.disconnect.assert_called_once()
        self.assertFalse((await diagnose(c, {}, set())).available)

    async def test_session_exclusive_even_after_disconnect(self):
        s = session()
        c = client(s)
        with self.assertRaises(CommissioningRejected):
            client(s)
        await c.connect()
        c.disconnect()
        with self.assertRaises(CommissioningRejected):
            client(s)
        with self.assertRaises(CommissioningRejected):
            await c.connect()

    async def test_vendor_reconnect_invalidates_inflight_read(self):
        s = session()
        c = client(s)
        await c.connect()
        async def drift():
            s.disconnectedEvent.emit()
            s.connectedEvent.emit()
            return []
        s.reqPositionsAsync.side_effect = drift
        result = await diagnose(c, {}, {9})
        self.assertFalse(result.available or result.execution_authorized)
        self.assertFalse((await diagnose(c, {}, set())).available)
        with self.assertRaises(CommissioningRejected):
            await c.connect()

    async def test_preconnected_session_rejected_without_touching_transport(self):
        s=session()
        s.isConnected.return_value=True
        with self.assertRaisesRegex(CommissioningRejected,"vendor_session_preconnected"):
            client(s)
        s.connectAsync.assert_not_awaited()
        s.disconnect.assert_not_called()

    async def test_preconnected_between_construction_and_connect(self):
        s=session()
        c=client(s)
        s.isConnected.return_value=True
        with self.assertRaisesRegex(CommissioningRejected,"vendor_session_preconnected"):
            await c.connect()
        s.connectAsync.assert_not_awaited()

    async def test_duplicate_connected_event_during_handshake(self):
        s=session()
        async def duplicate(**kwargs):
            s.isConnected.return_value=True
            s.connectedEvent.emit()
            s.connectedEvent.emit()
        s.connectAsync.side_effect=duplicate
        with self.assertRaises(CommissioningRejected):
            await client(s).connect()
        s.disconnect.assert_called_once()

    async def test_generation_drift_blocks_next_request(self):
        s=session()
        c=client(s)
        await c.connect()
        async def drift():
            s.disconnectedEvent.emit()
            return []
        s.reqPositionsAsync.side_effect=drift
        result=await diagnose(c,{},set())
        self.assertFalse(result.available)
        s.reqAllOpenOrdersAsync.assert_not_awaited()

    async def test_immutable_evidence_defensive_copy(self):
        positions={7:Decimal(2)}
        orders={9}
        ev=evidence(positions,orders)
        positions[7]=Decimal(99)
        orders.add(10)
        self.assertEqual(ev.positions,{7:Decimal(2)})
        self.assertEqual(ev.open_orders,{9})
        with self.assertRaises(TypeError):
            ev.positions[7]=Decimal(3)
        with self.assertRaises(AttributeError):
            ev.open_orders.add(11)

    async def test_cancel_preserved_when_disconnect_raises(self):
        s=session()
        c=client(s)
        await c.connect()
        started=asyncio.Event()
        async def slow():
            started.set()
            await asyncio.sleep(10)
        s.reqPositionsAsync.side_effect=slow
        s.disconnect.side_effect=OSError("synthetic")
        task=asyncio.create_task(diagnose(c,{},set()))
        await started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse((await diagnose(c,{},set())).available)

    async def test_stale_mid_collection_blocks_orders(self):
        from unittest.mock import patch
        s=session()
        c=client(s)
        await c.connect()
        ev=evidence({},set(),observed_monotonic=100.0)
        with patch("app.broker.paper_commissioning._monotonic",side_effect=[100.0,100.0,100.0,131.0]):
            result=await c.diagnose(evidence=ev,expected_organization=ORG)
        self.assertFalse(result.available)
        s.reqAllOpenOrdersAsync.assert_not_awaited()

    async def test_missing_orders_not_empty_and_no_broker_reads(self):
        s=session()
        c=client(s)
        await c.connect()
        result=await diagnose(c,{},None)
        self.assertFalse(result.available or result.positions_match or result.open_orders_match)
        s.reqPositionsAsync.assert_not_awaited()
        s.reqAllOpenOrdersAsync.assert_not_awaited()

    async def test_no_connected_event_rejected(self):
        s=session()
        async def no_event(**kwargs):
            s.isConnected.return_value=True
        s.connectAsync.side_effect=no_event
        with self.assertRaises(CommissioningRejected):
            await client(s).connect()
        s.disconnect.assert_called_once()
