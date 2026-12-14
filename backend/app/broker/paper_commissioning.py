"""OPS-4.5 isolated, read-only commissioning candidate.

No production startup path, DB writes, order actions or external connection
in this module. A future separately approved launcher must provide an
authenticated session. Existing application schedulers are not used.
"""
from __future__ import annotations

import asyncio
import re
from decimal import Decimal
from dataclasses import dataclass
from typing import Any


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


def quantities(rows, account):
    result = {}
    if rows is None:
        raise CommissioningRejected("positions_unavailable")
    for row in rows:
        if row.account != account:
            raise CommissioningRejected("position_account_mismatch")
        key = row.contract.conId
        quantity = Decimal(str(row.position))
        if not isinstance(key, int) or key <= 0 or not quantity.is_finite() or key in result:
            raise CommissioningRejected("position_invalid_or_ambiguous")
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
        if not isinstance(key, int) or key <= 0 or key in result:
            raise CommissioningRejected("order_identity_invalid")
        result.add(key)
    return result


async def reconcile(session, *, expected_account, ledger_positions, ledger_open_orders,
                    timeout=10.0) -> Diagnostic:
    """Fresh broker round trips, never use cached positions or fills as proof.

    The caller supplies account-scoped ledger evidence. Matching quantities
    and order IDs is diagnostic only, not proof of history or execution safety.
    """
    try:
        validate_identity(session, expected_account)
        if ledger_positions is None or ledger_open_orders is None:
            raise CommissioningRejected("ledger_unavailable")
        async def read():
            positions = await session.reqPositionsAsync()
            validate_identity(session, expected_account)
            working = await session.reqAllOpenOrdersAsync()
            validate_identity(session, expected_account)
            return quantities(positions, expected_account), orders(working, expected_account)
        positions, working = await asyncio.wait_for(read(), timeout=timeout)
        return Diagnostic(True, positions == ledger_positions,
                          working == ledger_open_orders,
                          reason="history_not_verified")
    except Exception:
        return Diagnostic(False, False, False, reason="reconciliation_unavailable")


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
        self.__session = session
        self.__account = expected_account

    async def connect(self):
        # Private fixed endpoint; no user-supplied destination or client ID.
        # Only a separately approved launcher may call this method.
        try:
            await self.__session.connectAsync(host="ibkr-gateway", port=4004,
                                              clientId=2, readonly=True,
                                              account=self.__account, timeout=5,
                                              raiseSyncErrors=True)
            validate_identity(self.__session, self.__account)
        except BaseException:
            self.__session.disconnect()
            raise CommissioningRejected("paper_connection_rejected") from None

    async def diagnose(self, *, ledger_positions, ledger_open_orders):
        result = await reconcile(self.__session, expected_account=self.__account,
                                 ledger_positions=ledger_positions,
                                 ledger_open_orders=ledger_open_orders)
        if not result.available:
            self.__session.disconnect()
        return result

    def disconnect(self):
        self.__session.disconnect()
