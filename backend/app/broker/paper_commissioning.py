"""OPS-4.5 isolated, read-only commissioning candidate.

No production startup path, DB writes, order actions or external connection
in this module. A future separately approved launcher must provide an
authenticated session. Existing application schedulers are not used.
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from decimal import Decimal
from dataclasses import dataclass
from typing import Any, Mapping, Callable
from types import MappingProxyType
import math

_monotonic = time.monotonic


class CommissioningRejected(RuntimeError):
    """Redacted failure; no account identifiers in exception text."""


def validate_identity(session, expected_account: str) -> None:
    if not isinstance(expected_account, str) or not re.fullmatch(r"DU[0-9]+", expected_account):
        raise CommissioningRejected("paper_account_required")
    if not session.isConnected():
        raise CommissioningRejected("session_disconnected")
    if tuple(session.managedAccounts()) != (expected_account,):
        raise CommissioningRejected("account_identity_mismatch")


@dataclass(frozen=True)
class Diagnostic:
    available: bool
    positions_match: bool
    open_orders_match: bool
    history_verified: bool = False
    execution_authorized: bool = False
    reason: str = "history_not_verified"
    balances_available: bool = False
    full_orders_verified: bool = False


def quantities(rows, account):
    result = {}
    seen = set()
    if rows is None:
        raise CommissioningRejected("positions_unavailable")
    for row in rows:
        if row.account != account:
            raise CommissioningRejected("position_account_mismatch")
        key = row.contract.conId
        quantity = Decimal(str(row.position))
        if type(key) is not int or key <= 0 or not quantity.is_finite() or key in seen:
            raise CommissioningRejected("position_invalid_or_ambiguous")
        seen.add(key)
        if quantity:
            result[key] = quantity
    return result


def orders(rows, account):
    result = set()
    if rows is None:
        raise CommissioningRejected("orders_unavailable")
    for row in rows:
        order = row.order
        if order.account != account:
            raise CommissioningRejected("order_account_mismatch")
        key = order.permId
        if type(key) is not int or key <= 0 or key in result:
            raise CommissioningRejected("order_identity_invalid")
        result.add(key)
    return result


async def reconcile(session, *, expected_account, ledger_positions, ledger_open_orders,
                    timeout=10.0, checkpoint: Callable[[], None] | None = None) -> Diagnostic:
    """Fresh broker round trips, never use cached positions or fills as proof.

    The caller supplies account-scoped ledger evidence. Matching quantities
    and order IDs is diagnostic only, not proof of history or execution safety.
    """
    try:
        validate_identity(session, expected_account)
        if ledger_positions is None or ledger_open_orders is None:
            raise CommissioningRejected("ledger_unavailable")
        def check():
            validate_identity(session, expected_account)
            if checkpoint is not None:
                checkpoint()
        async def read():
            check()
            positions = quantities(await session.reqPositionsAsync(), expected_account)
            check()
            working = orders(await session.reqAllOpenOrdersAsync(), expected_account)
            check()
            return positions, working
        positions, working = await asyncio.wait_for(read(), timeout=timeout)
        return Diagnostic(True, positions == ledger_positions,
                          working == ledger_open_orders,
                          reason="history_not_verified")
    except Exception:
        return Diagnostic(False, False, False, reason="reconciliation_unavailable")


@dataclass(frozen=True)
class ScopedEvidence:
    account: str
    organization_id: uuid.UUID
    observed_monotonic: float
    positions: Mapping[int, Decimal] | None
    open_orders: frozenset[int] | None

    def __post_init__(self):
        # Preserve unknown/malformed shape as unavailable, never as empty.
        positions = self.positions
        orders = self.open_orders
        object.__setattr__(self, "positions", MappingProxyType(dict(positions)) if isinstance(positions, Mapping) else None)
        object.__setattr__(self, "open_orders", frozenset(orders) if isinstance(orders, (set, frozenset)) else None)


def validate_age(observed, now):
    if (type(observed) not in (float, int) or type(now) not in (float, int)
            or not math.isfinite(observed) or not math.isfinite(now)
            or not 0 <= now - observed <= 30):
        raise CommissioningRejected("ledger_stale")


def validate_evidence(evidence, account, organization, now):
    if not isinstance(evidence, ScopedEvidence) or evidence.account != account:
        raise CommissioningRejected("ledger_scope_invalid")
    if not isinstance(organization, uuid.UUID) or evidence.organization_id != organization:
        raise CommissioningRejected("ledger_scope_invalid")
    validate_age(evidence.observed_monotonic, now)
    if not isinstance(evidence.positions, MappingProxyType) or not isinstance(evidence.open_orders, frozenset):
        raise CommissioningRejected("ledger_shape_invalid")
    if any(type(k) is not int or k <= 0 or not isinstance(v, Decimal)
           or not v.is_finite() or not v for k,v in evidence.positions.items()):
        raise CommissioningRejected("ledger_position_invalid")
    if any(type(k) is not int or k <= 0 for k in evidence.open_orders):
        raise CommissioningRejected("ledger_order_invalid")


class PaperCommissioningClient:
    """Explicit read-only adapter for a future dedicated diagnostic launcher.

    No public attribute forwarding or order methods. Inject session for tests.
    Never instantiate from the current FastAPI scheduler/factory.
    """
    def __init__(self, session: Any, *, expected_account: str,
                 trading_mode: str, execution_enabled: bool, auth_enabled: bool):
        if trading_mode != "paper" or execution_enabled is not False or auth_enabled is not True:
            raise CommissioningRejected("unsafe_commissioning_configuration")
        if not isinstance(expected_account, str) or not re.fullmatch(r"DU[0-9]+", expected_account):
            raise CommissioningRejected("paper_account_required")
        # A session is permanently dedicated to its first adapter. No reuse
        # after disconnect: late callbacks must not cross ownership boundaries.
        if getattr(session, "_olbos_commissioning_owned", False):
            raise CommissioningRejected("vendor_session_already_owned")
        if session.isConnected():
            raise CommissioningRejected("vendor_session_preconnected")
        session._olbos_commissioning_owned = True
        self.__session = session
        self.__account = expected_account
        self.__connected = False
        self.__lock = asyncio.Lock()
        self.__generation = 0
        self.__connecting = False
        self.__connect_events = 0
        self.__retired = False
        # Require lifecycle events rather than guessing from isConnected().
        try:
            session.connectedEvent += self.__vendor_connected
            session.disconnectedEvent += self.__vendor_disconnected
        except Exception:
            self.__retired = True
            raise CommissioningRejected("vendor_lifecycle_unavailable") from None

    def __vendor_connected(self, *args):
        if not self.__connecting or self.__connect_events:
            self.__invalidate()
        else:
            self.__connect_events += 1

    def __vendor_disconnected(self, *args):
        self.__invalidate()

    def __invalidate(self):
        self.__generation += 1
        self.__connected = False
        self.__retired = True

    async def connect(self):
        async with self.__lock:
            if self.__connected or self.__retired:
                raise CommissioningRejected("session_not_reusable")
            if self.__session.isConnected():
                self.__invalidate()
                raise CommissioningRejected("vendor_session_preconnected")
            generation = self.__generation
            self.__connecting = True
            try:
                await asyncio.wait_for(self.__session.connectAsync(
                    host="ibkr-gateway", port=4004, clientId=2,
                    readonly=True, account=self.__account, timeout=5,
                    raiseSyncErrors=True), timeout=6)
                validate_identity(self.__session, self.__account)
                if self.__retired or generation != self.__generation or self.__connect_events != 1:
                    raise CommissioningRejected("session_invalidated")
                self.__connected = True
                self.__generation += 1
            except asyncio.CancelledError:
                self.__retire_after_failure()
                raise
            except Exception:
                self.__retire_after_failure()
                raise CommissioningRejected("paper_connection_rejected") from None
            finally:
                self.__connecting = False

    async def diagnose(self, *, evidence, expected_organization):
        async with self.__lock:
            if not self.__connected:
                return Diagnostic(False, False, False, reason="session_not_established")
            generation = self.__generation
            try:
                validate_evidence(evidence, self.__account, expected_organization, _monotonic())
                def checkpoint():
                    self.__checkpoint(generation)
                    validate_evidence(evidence, self.__account, expected_organization, _monotonic())
                checkpoint()
                positions, open_orders = dict(evidence.positions), set(evidence.open_orders)
                result = await reconcile(self.__session, expected_account=self.__account,
                                         ledger_positions=positions, ledger_open_orders=open_orders, checkpoint=checkpoint)
                checkpoint()
                if (generation != self.__generation or not self.__connected
                        or not result.available or positions != evidence.positions
                        or open_orders != evidence.open_orders):
                    raise CommissioningRejected("reconciliation_invalidated")
                return result
            except asyncio.CancelledError:
                self.__retire_after_failure()
                raise
            except Exception:
                self.__retire_after_failure()
                return Diagnostic(False, False, False, reason="reconciliation_unavailable")

    async def diagnose_from_ledger(self, *, connection, authenticated_user_id, expected_organization):
        """Read-only scoped DB diagnostic; missing order evidence stays unknown.

        No cached accountSummaryAsync: request explicit account summary.
        The vendor request result is a fresh response, not a broker timestamp.
        """
        from app.services.paper_commissioning_evidence import read_only_scoped_fills, fresh_summary, order_attributes
        async with self.__lock:
            if not self.__connected:
                return Diagnostic(False, False, False, reason="session_not_established")
            generation = self.__generation
            try:
                async def read():
                    self.__checkpoint(generation)
                    ledger = await read_only_scoped_fills(connection, authenticated_user_id=authenticated_user_id,
                        organization_id=expected_organization, account=self.__account)
                    def checkpoint():
                        self.__checkpoint(generation)
                        if ledger.account != self.__account or ledger.organization_id != expected_organization:
                            raise CommissioningRejected("ledger_scope_invalid")
                        validate_age(ledger.observed_monotonic, _monotonic())
                    checkpoint()
                    balances = await fresh_summary(self.__session, self.__account)
                    checkpoint()
                    positions = quantities(await self.__session.reqPositionsAsync(), self.__account)
                    checkpoint()
                    working = order_attributes(await self.__session.reqAllOpenOrdersAsync(), self.__account)
                    checkpoint()
                    # No durable permanent-ID order mapping or complete fill
                    # coverage in existing schema. Never claim a clean book.
                    return Diagnostic(True, positions == ledger.positions, False,
                                      reason="order_ledger_and_history_unverified",
                                      balances_available=bool(balances)), ledger
                result, ledger = await asyncio.wait_for(read(),timeout=10)
                self.__checkpoint(generation)
                validate_age(ledger.observed_monotonic, _monotonic())
                return result
            except asyncio.CancelledError:
                self.__retire_after_failure()
                raise
            except Exception:
                self.__retire_after_failure()
                return Diagnostic(False, False, False, reason="reconciliation_unavailable")

    def __checkpoint(self, generation):
        if self.__retired or not self.__connected or generation != self.__generation:
            raise CommissioningRejected("reconciliation_invalidated")
        validate_identity(self.__session, self.__account)

    def __retire_after_failure(self):
        # Keep the original cancellation or rejection even if transport cleanup fails.
        try:
            self.disconnect()
        except CommissioningRejected:
            pass

    def disconnect(self):
        self.__invalidate()
        try:
            self.__session.disconnect()
        except Exception:
            raise CommissioningRejected("disconnect_failed") from None
