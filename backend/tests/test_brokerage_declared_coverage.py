from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

import unittest

from app.services.brokerage_declared_coverage import (
    CoverageEvidence,
    Interval,
    evaluate_declared_coverage,
)


def day(number):
    return datetime(2026, 1, number, tzinfo=timezone.utc)


def test_coverage_unions_adjacent_intervals_and_preserves_scope_and_cutoff():
    org, account = uuid4(), uuid4()
    base = CoverageEvidence(org, account, "execution", Interval(day(1), day(2)),
                            uuid4(), day(5), "complete", "synthetic", "fixture")
    adjacent = replace(base, interval=Interval(day(2), day(3)))
    foreign = replace(base, brokerage_account_id=uuid4(), interval=Interval(day(3), day(4)))
    late = replace(base, interval=Interval(day(3), day(4)), reviewed_at=day(6))
    rejected = replace(base, interval=Interval(day(3), day(4)), batch_status="rejected")
    cash = replace(base, category="cash", interval=Interval(day(1), day(4)))

    executions, balances = evaluate_declared_coverage(
        organization_id=org, brokerage_account_id=account, categories=("execution", "cash"),
        requested=Interval(day(1), day(4)), cutoff=day(5),
        evidence=(adjacent, foreign, late, rejected, cash, base),
    )
    assert executions.gaps == (Interval(day(3), day(4)),)
    assert executions.evidence == (base, adjacent)
    assert executions.excluded == ((rejected, "batch_rejected"),)
    assert balances.gaps == ()
    assert balances.evidence == (cash,)


def test_empty_coverage_retains_entire_interval_and_rejects_naive_cutoff():
    requested = Interval(day(1), day(2))
    args = dict(organization_id=uuid4(), brokerage_account_id=uuid4(),
                categories=("cash",), requested=requested, evidence=())
    assert evaluate_declared_coverage(cutoff=day(3), **args)[0].gaps == (requested,)
    with unittest.TestCase().assertRaisesRegex(ValueError, "UTC"):
        evaluate_declared_coverage(cutoff=datetime(2026, 1, 3), **args)
