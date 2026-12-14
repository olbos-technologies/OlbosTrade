"""Read-only diagnostic evidence. No broker connection or database writes.

The existing ledger is option-fill-only and has no authoritative IBKR
permanent-order-ID mapping. Never turn that absence into an empty book.
"""
from dataclasses import dataclass
from decimal import Decimal
import re
import time
import uuid
from typing import Mapping
from types import MappingProxyType

from sqlalchemy import text
from app.broker.paper_commissioning import CommissioningRejected, validate_age


@dataclass(frozen=True)
class LedgerObservation:
    account: str
    organization_id: uuid.UUID
    positions: Mapping[int, Decimal]
    observed_monotonic: float
    open_orders: None = None
    history_verified: bool = False

    def __post_init__(self):
        object.__setattr__(self, "positions", MappingProxyType(dict(self.positions)))


async def read_scoped_fills(connection, *, authenticated_user_id, organization_id, account):
    """Caller must supply a dedicated read-only DB connection and trusted user.

    One statement checks ownership and reads the scoped rows in one snapshot.
    No lazy organization creation, ORM autoflush, commit or write.
    The account is an operator-pinned identifier, not a client request value.
    This does not establish account ownership at IBKR or complete history.
    """
    if (not isinstance(authenticated_user_id, uuid.UUID)
            or not isinstance(organization_id, uuid.UUID)
            or not isinstance(account, str) or not re.fullmatch(r"DU[0-9]+", account)):
        raise CommissioningRejected("scope_invalid")
    start = time.monotonic()
    query = text("""
        SELECT o.id AS owner_id, f.contract_id, f.signed_filled_quantity,
               f.broker_execution_id
        FROM organizations o
        JOIN organization_members m ON m.organization_id = o.id
        LEFT JOIN broker_execution_fills f
          ON f.organization_id = o.id AND f.broker = 'ibkr'
         AND f.broker_account_id = :account
        WHERE o.id = :org AND o.kind = 'personal'
          AND o.personal_for_user_id = :uid AND m.user_id = :uid
          AND m.role = 'owner'
    """)
    result = await connection.execute(query, {"org": organization_id,
                                             "uid": authenticated_user_id, "account": account})
    rows = result.mappings().all()
    validate_age(start, time.monotonic())
    if not rows:
        raise CommissioningRejected("ledger_unavailable")
    totals, seen = {}, set()
    for row in rows:
        if row["owner_id"] != organization_id:
            raise CommissioningRejected("ledger_scope_invalid")
        cid, qty, eid = row["contract_id"], row["signed_filled_quantity"], row["broker_execution_id"]
        if cid is None and qty is None and eid is None:
            if len(rows) != 1:
                raise CommissioningRejected("ledger_invalid")
            continue
        if (not isinstance(cid,str) or not re.fullmatch(r"[0-9]+",cid)
                or int(cid)<=0 or type(qty) is not int or qty==0
                or not isinstance(eid,str) or not eid or eid in seen):
            raise CommissioningRejected("ledger_invalid")
        seen.add(eid)
        key=int(cid)
        totals[key]=totals.get(key,Decimal(0))+Decimal(qty)
    return LedgerObservation(account,organization_id,{k:v for k,v in totals.items() if v},start)


def balance_values(rows, account):
    """Require exactly one USD value per required tag; no zero fallback."""
    required={"NetLiquidation","TotalCashValue","BuyingPower"}
    result={}
    for row in rows:
        if row.account != account:
            raise CommissioningRejected("balance_account_mismatch")
        if row.tag not in required:
            continue
        if row.currency != "USD" or row.tag in result:
            raise CommissioningRejected("balance_currency_or_duplicate")
        value=Decimal(str(row.value))
        if not value.is_finite():
            raise CommissioningRejected("balance_invalid")
        result[row.tag]=value
    if set(result)!=required:
        raise CommissioningRejected("balance_unavailable")
    return result


def order_attributes(rows, account):
    """Compare supported plain single-leg orders; reject complex/unknown types.

    Permanent ID alone is insufficient. This is a diagnostic subset, not
    comprehensive comparison of every IBKR order feature.
    """
    result={}
    for trade in rows:
        o,c,s=trade.order,trade.contract,trade.orderStatus
        if o.account!=account or type(o.permId) is not int or o.permId<=0 or o.permId in result:
            raise CommissioningRejected("order_identity_invalid")
        if (type(c.conId) is not int or c.conId<=0 or c.secType not in ("STK","OPT")
                or o.action not in ("BUY","SELL") or o.orderType not in ("MKT","LMT","STP","STP LMT")
                or o.tif not in ("DAY","GTC") or o.parentId or o.ocaGroup
                or o.conditions or o.algoStrategy):
            raise CommissioningRejected("unsupported_order_attributes")
        total,filled,remaining=(Decimal(str(v)) for v in (o.totalQuantity,s.filled,s.remaining))
        if (not all(v.is_finite() for v in (total,filled,remaining))
                or total<=0 or min(filled,remaining)<0 or filled+remaining!=total):
            raise CommissioningRejected("order_quantity_invalid")
        limit=Decimal(str(o.lmtPrice)) if o.orderType in ("LMT","STP LMT") else None
        stop=Decimal(str(o.auxPrice)) if o.orderType in ("STP","STP LMT") else None
        if any(v is not None and (not v.is_finite() or v<=0 or v>=Decimal("1e100")) for v in (limit,stop)):
            raise CommissioningRejected("order_price_invalid")
        if s.status not in ("Submitted","PreSubmitted","PendingSubmit","PendingCancel","ApiPending"):
            raise CommissioningRejected("order_status_invalid")
        result[o.permId]=(c.conId,c.secType,o.action,o.orderType,o.tif,total,filled,remaining,limit,stop,s.status,
                          bool(o.outsideRth),bool(o.transmit))
    return result

async def fresh_summary(session, account):
    """0.9.86 reqAccountSummaryAsync completes a request, not a row list.

    Dedicated session only: use a unique request ID and capture the matching
    wrapper callback, never the shared cache. Restore callback and cancel
    subscription even on timeout. No concurrent summary consumers permitted.
    """
    from types import SimpleNamespace
    wrapper = session.wrapper
    if getattr(wrapper, '_olbos_summary_active', False):
        raise CommissioningRejected('summary_already_active')
    req_id = session.client.getReqId()
    used = getattr(wrapper, '_olbos_summary_used_ids', None)
    if used is None:
        used = wrapper._olbos_summary_used_ids = set()
    if type(req_id) is not int or req_id <= 0 or req_id in used:
        raise CommissioningRejected('summary_request_id_reused_or_invalid')
    if any(req_id in mapping for mapping in (wrapper._futures, wrapper._results, wrapper._reqId2Contract)):
        raise CommissioningRejected('summary_request_collision')
    original = wrapper.accountSummary
    original_end = wrapper.accountSummaryEnd
    completed = False
    rows = []
    def capture(rid, acct, tag, value, currency):
        if rid == req_id:
            rows.append(SimpleNamespace(account=acct, tag=tag, value=value, currency=currency))
        original(rid, acct, tag, value, currency)
    def capture_end(rid):
        nonlocal completed
        if rid == req_id:
            completed = True
        original_end(rid)
    used.add(req_id)
    wrapper._olbos_summary_active = True
    future = None
    try:
        future = wrapper.startReq(req_id)
        wrapper.accountSummary = capture
        wrapper.accountSummaryEnd = capture_end
        session.client.reqAccountSummary(req_id, "All", "NetLiquidation,TotalCashValue,BuyingPower")
        await future
        if not completed:
            raise CommissioningRejected('summary_completion_unverified')
        return balance_values(rows, account)
    finally:
        import sys
        primary_failure = sys.exc_info()[0] is not None
        try:
            wrapper.accountSummary = original
            wrapper.accountSummaryEnd = original_end
            session.client.cancelAccountSummary(req_id)
        except Exception:
            if not primary_failure:
                raise
        finally:
            # The pinned vendor's completion handler may leave state when
            # the future is cancelled. Remove ONLY this request's entries.
            if future is not None and not future.done():
                future.cancel()
            elif future is not None and not future.cancelled():
                future.exception()
            wrapper._futures.pop(req_id, None)
            wrapper._results.pop(req_id, None)
            wrapper._reqId2Contract.pop(req_id, None)
            wrapper._olbos_summary_active = False


async def read_only_scoped_fills(connection, **scope):
    """Require a fresh connection and transaction-level read-only enforcement."""
    if connection.in_transaction():
        raise CommissioningRejected("fresh_transaction_required")
    async with connection.begin():
        await connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        mode = (await connection.execute(text("SHOW transaction_read_only"))).scalar_one()
        isolation = (await connection.execute(text("SHOW transaction_isolation"))).scalar_one()
        if mode != "on" or isolation != "repeatable read":
            raise CommissioningRejected("read_only_snapshot_required")
        return await read_scoped_fills(connection, **scope)


def require_authoritative_orders(ledger):
    """Existing schema cannot attest a complete broker order snapshot.

    No request flag, empty list or fill record can grant this authority.
    Until a reviewed durable snapshot source exists, always refuse.
    """
    raise CommissioningRejected("authoritative_order_evidence_unavailable")
