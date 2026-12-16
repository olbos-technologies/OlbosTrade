from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from app.services.brokerage_opening_reader import read_opening_evidence


@pytest.mark.asyncio
async def test_opening_reader_preserves_explicit_zero_cash_and_unknown_position():
    org, account, baseline = uuid4(), uuid4(), uuid4()
    opening = datetime(2026, 1, 1, tzinfo=timezone.utc)
    header = Mock()
    header.mappings.return_value = [{
        "id": baseline,
        "organization_id": org,
        "brokerage_account_id": account,
        "effective_at": opening,
        "recorded_at": opening,
        "version": 1,
        "supersedes_id": None,
        "sealed": True,
    }]
    session = AsyncMock()
    session.execute.side_effect = [header, [("USD", "SETTLED_CASH", Decimal(0))], []]

    evidence = await read_opening_evidence(
        session, organization_id=org, brokerage_account_id=account,
        opening_at=opening, cutoff=opening,
    )

    assert evidence.selection.status == "selected"
    assert evidence.cash[("USD", "SETTLED_CASH")] == Decimal(0)
    assert evidence.cash.get(("EUR", "SETTLED_CASH")) is None
    assert evidence.positions.get(uuid4()) is None
    for call in session.execute.await_args_list[1:]:
        params = call.args[0].compile().params
        assert set(params.values()) == {org, account, baseline}
