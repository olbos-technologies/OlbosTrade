"""Disabled compatibility installation transaction; no host adapter or CLI.

Only the isolated test implementation supplies Ops. A future host adapter must
use a shared lock, exact allowlists, independently derived fingerprints and
fresh live observations. No operation in this contract releases quarantine,
starts containers or writes an approval/receipt.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Protocol

import ibkr_br_netfilter_candidate as candidate
import ibkr_bridge_layout as layout
import ibkr_compatibility_scratch as scratch

INSTALL_ENABLED = False
_HEX = re.compile(r"[0-9a-f]{64}")


class Ops(Protocol):
    # All observations must be fresh and must raise on unreadable evidence.
    # bound_digest rederives the sealed plan from live endpoints, approved
    # baseline and independent scratch, not from the installed owned chain.
    def bound_digest(self) -> str: ...
    def quarantine_verified(self) -> bool: ...
    def recontain(self) -> bool: ...  # only adds the reviewed quarantine
    def activation(self) -> tuple[str, int]: ...
    def filter_snapshot(self) -> str: ...
    def guard_snapshot(self): ...  # exact prior owned nft texts, adapter-private
    def guard_fingerprints(self) -> tuple: ...
    def apply_guards(self, plan) -> bool: ...
    # Restore only owned tables, never overwrite an unexpected third-party
    # table; refuse if endpoint/namespace or ownership evidence is ambiguous.
    def restore_guards(self, snapshot, before, expected) -> bool: ...
    def filter_op(self, argv: tuple[str, ...]) -> bool: ...


@dataclass(frozen=True)
class Result:
    status: str
    reason: str
    sealed: str | None = None
    activation: tuple[str, int] | None = None
    guard_fingerprints: tuple[str, str] | None = None


def sealed_digest(plan, canonical_owned):
    canonical = scratch.verify_canonical(plan.owned_rules, canonical_owned)
    return hashlib.sha256(("compatibility-scratch-v1|" + plan.digest + "|" + canonical).encode()).hexdigest()


def activation_digest(sealed, fingerprints, expires):
    return hashlib.sha256(
        f"compatibility-install-v1|{sealed}|{fingerprints[0]}|{fingerprints[1]}|{expires}".encode()
    ).hexdigest()


def _stage(plan, canonical, observed):
    """Exact complete filter snapshot as a monotonic 0..5 installation stage.

    0=baseline, 1=unreferenced empty child, 2..4=ordered prefix of child
    matches, 5=exact first hook. Anything else is ambiguous; never flush it.
    """
    lines, tokens = layout._lines(observed)
    want, _ = layout._lines(canonical)
    child = [line for line, argv in zip(lines, tokens) if argv[1] == layout.CHAIN]
    hooks = [line for line in lines if line == layout.HOOK]
    remaining = tuple(line for line, argv in zip(lines, tokens)
                      if argv[1] != layout.CHAIN and line != layout.HOOK)
    if (remaining != plan.filter_baseline or any(layout.CHAIN in line for line in remaining)
            or child != want[:len(child)] or len(child) > len(want) or len(hooks) > 1):
        raise ValueError("unexpected filter layout")
    if hooks:
        if len(child) != 4:
            raise ValueError("hook before complete child")
        layout.verify_installed("\n".join(plan.filter_baseline) + "\n", observed, canonical)
        return 5
    return len(child)


def _operations(plan):
    chain = plan.owned_chain
    # No flush, no wholesale restore, no policy edits; each inverse targets
    # precisely the rule/chain that the corresponding forward action adds.
    return (
        (("-N", chain), ("-X", chain)),
        *((("-A", chain, *rule), ("-D", chain, *rule)) for rule in plan.owned_rules),
        (("-I", "DOCKER-USER", "1", *plan.hook), ("-D", "DOCKER-USER", *plan.hook)),
    )


def install(ops: Ops, plan, canonical_owned, expected_guards, *, enabled=None,
            clock=time.time):
    """A testable orchestration candidate, deliberately disabled by default.

    An apply error does not release quarantine. Any uncertain partial change
    triggers containment and only exact, ownership-scoped recovery. A verified
    installation still leaves the quarantine in place and needs later review.
    """
    # Explicitly test-only; changing the constant cannot introduce a live path.
    if enabled is not True or INSTALL_ENABLED is not False:
        return Result("refused", "installation disabled outside a test harness")
    guards_attempted, filter_attempted, completed = False, False, 0
    attempted_stage = None
    prior = before = None
    original_activation = None
    try:
        if (plan.owned_chain != layout.CHAIN or len(plan.owned_rules) != 3
                or plan.owned_rules[-1] != ("-j", "DROP")
                or "-A DOCKER-USER " + " ".join(plan.hook) != layout.HOOK):
            raise ValueError("invalid owned plan")
        identity = json.loads(plan.identity_json)
        rendered = candidate.render(identity['records'], identity['endpoints'], identity['endpoints'])
        if (tuple(tuple(r) for r in rendered['owned_chain_rules']) != plan.owned_rules
                or tuple(rendered['docker_user_hook']) != plan.hook):
            raise ValueError('owned plan differs from renderer')
        canonical_owned = scratch.verify_canonical(plan.owned_rules, canonical_owned)
        sealed = sealed_digest(plan, canonical_owned)
        if (not isinstance(expected_guards, tuple) or len(expected_guards) != 2
                or not all(isinstance(v, str) and _HEX.fullmatch(v) for v in expected_guards)):
            raise ValueError("unverified guard expectation")

        def precondition(stage):
            nonlocal original_activation
            if ops.quarantine_verified() is not True:
                raise ValueError("quarantine not verified")
            if ops.bound_digest() != sealed or _stage(plan, canonical_owned, ops.filter_snapshot()) != stage:
                raise ValueError("plan or filter drift")
            approval = ops.activation()
            digest, expires = approval
            now = clock()
            if (type(expires) is not int or not now < expires <= now + 3600
                    or digest != activation_digest(sealed, expected_guards, expires)
                    or (original_activation is not None and approval != original_activation)):
                raise ValueError("activation missing, changed or expired")
            original_activation = approval

        precondition(0)
        before = ops.guard_fingerprints()
        if (not isinstance(before, tuple) or len(before) != 2
                or not all(v is None or isinstance(v, str) and _HEX.fullmatch(v) for v in before)):
            raise ValueError("prior guard fingerprint unreadable")
        prior = ops.guard_snapshot()
        if prior is None or ops.guard_fingerprints() != before:
            raise ValueError("prior guard snapshot changed")
        precondition(0)
        guards_attempted = True
        if ops.apply_guards(plan) is not True or ops.guard_fingerprints() != expected_guards:
            raise ValueError("guard installation not verified")
        for index, (forward, _) in enumerate(_operations(plan)):
            precondition(index)
            if ops.guard_fingerprints() != expected_guards:
                raise ValueError("guard drift before filter operation")
            filter_attempted, attempted_stage = True, index + 1
            if ops.filter_op(forward) is not True:
                raise ValueError("filter operation failed")
            if _stage(plan, canonical_owned, ops.filter_snapshot()) != attempted_stage:
                raise ValueError("filter operation not verified")
            completed = attempted_stage
        precondition(5)
        if ops.guard_fingerprints() != expected_guards or ops.quarantine_verified() is not True:
            raise ValueError("final guard or containment drift")
        return Result("verified_quarantined", "all owned rules verified; quarantine retained",
                      sealed, original_activation, expected_guards)
    except Exception:
        if not guards_attempted and not filter_attempted:
            return Result("refused", "preconditions unavailable or invalid")
        try:
            if ops.quarantine_verified() is not True:
                if ops.recontain() is not True or ops.quarantine_verified() is not True:
                    return Result("containment_unverified", "stop; do not attach or start")
            # Only reverse a known stage within the exact baseline, never
            # modify a concurrently changed filter or unknown child rule.
            stage = _stage(plan, canonical_owned, ops.filter_snapshot())
            if filter_attempted:
                if stage not in (completed, attempted_stage):
                    return Result("rollback_unverified", "unexpected owned filter stage; quarantine retained")
            elif stage != 0:
                return Result("rollback_unverified", "unowned filter change; quarantine retained")
            for pos in range(stage - 1, -1, -1):
                if (ops.quarantine_verified() is not True
                        or _stage(plan, canonical_owned, ops.filter_snapshot()) != pos + 1):
                    raise ValueError("recovery precondition changed")
                if ops.filter_op(_operations(plan)[pos][1]) is not True:
                    raise ValueError("inverse operation failed")
                if _stage(plan, canonical_owned, ops.filter_snapshot()) != pos:
                    raise ValueError("inverse operation not verified")
            if (ops.quarantine_verified() is not True
                    or _stage(plan, canonical_owned, ops.filter_snapshot()) != 0):
                raise ValueError("baseline not restored")
            if guards_attempted and (ops.restore_guards(prior, before, expected_guards) is not True
                                     or ops.guard_fingerprints() != before):
                raise ValueError("guard restore unverified")
            if (ops.quarantine_verified() is not True
                    or _stage(plan, canonical_owned, ops.filter_snapshot()) != 0
                    or ops.guard_fingerprints() != before):
                raise ValueError("containment or baseline changed during recovery")
            return Result("rolled_back_quarantined", "exact baseline restored; quarantine retained")
        except Exception:
            try:
                if ops.quarantine_verified() is not True:
                    if ops.recontain() is not True or ops.quarantine_verified() is not True:
                        return Result("containment_unverified", "stop; do not attach or start")
            except Exception:
                return Result("containment_unverified", "stop; do not attach or start")
            return Result("rollback_unverified", "stop; quarantine retained, manual review required")
