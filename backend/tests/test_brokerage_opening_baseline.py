from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from app.services.brokerage_opening_baseline import BaselineHeader, select_opening_baseline


def day(number):
    return datetime(2026, 1, number, tzinfo=timezone.utc)


def test_opening_baseline_selection_respects_scope_boundary_and_cutoff():
    org, account = uuid4(), uuid4()
    original = BaselineHeader(uuid4(), org, account, day(1), day(2), 1, None, True)
    correction = replace(original, id=uuid4(), recorded_at=day(4), version=2,
                         supersedes_id=original.id)
    other_account = replace(original, id=uuid4(), brokerage_account_id=uuid4())
    other_boundary = replace(original, id=uuid4(), effective_at=day(2))
    args = dict(organization_id=org, brokerage_account_id=account, opening_at=day(1))
    headers = (correction, other_account, other_boundary, original)

    assert select_opening_baseline(**args, cutoff=day(3), headers=headers).header == original
    assert select_opening_baseline(**args, cutoff=day(4), headers=headers).header == correction
    assert select_opening_baseline(
        **args, cutoff=day(4), headers=(other_account, other_boundary)
    ).status == "missing"
    assert select_opening_baseline(**args, cutoff=day(4), headers=(correction,)).status == "invalid_chain"
    assert select_opening_baseline(
        **args, cutoff=day(4), headers=(original, replace(correction, sealed=False))
    ).status == "unsealed"
