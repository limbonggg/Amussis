"""Organize-stage validation policy and reflect-ledger reconciliation."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.cluster.semantics import cluster_is_active
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine._plan.triage.validation.backlog_decisions import BacklogDecision
from amussis.engine._plan.triage.validation.reflect_accounting import ReflectDisposition, decision_kind_or_none
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids

logger = logging.getLogger(__name__)


class UnknownDispositionDecision(ValueError):
    """A persisted disposition carries a decision outside cluster/permanent_skip.

    Raised by the organize validators instead of casting the raw string into
    the typed ledger: an unknown value can never match, so organize must
    refuse (fail-closed) rather than proceed.
    """

    def __init__(self, issue_id: str, raw_decision: object) -> None:
        self.issue_id = issue_id
        self.raw_decision = raw_decision
        super().__init__(
            f"persisted disposition for {issue_id!r} has unknown decision "
            f"{raw_decision!r} (expected cluster/permanent_skip)"
        )


@dataclass(frozen=True)
class ActualDisposition:
    """What actually happened to an issue in plan state."""

    kind: Literal["clustered", "skipped", "deferred", "unplaced"]
    cluster_name: str = ""

    def describe(self, intended: ReflectDisposition | None = None) -> str:
        """Human-readable description for error messages."""
        kind: str = self.kind
        if kind == "skipped":
            return "permanently skipped"
        if kind == "deferred":
            return "temporarily deferred without a cluster"
        if kind == "clustered":
            if intended and intended.decision == "cluster" and self.cluster_name != intended.target:
                return f'in cluster "{self.cluster_name}" (expected "{intended.target}")'
            return f'clustered in "{self.cluster_name}"'
        if kind == "unplaced":
            if intended and intended.decision == "cluster":
                return "not in any cluster"
            return "not skipped, not clustered"
        return "unknown state"


@dataclass(frozen=True)
class LedgerMismatch:
    """One issue where plan state diverges from the reflect disposition."""

    intended: ReflectDisposition
    actual: ActualDisposition

    @property
    def issue_id(self) -> str:
        return self.intended.issue_id

    @property
    def expected_decision(self) -> str:
        return self.intended.decision

    @property
    def expected_target(self) -> str:
        return self.intended.target

    @property
    def actual_state(self) -> str:
        return self.actual.describe(self.intended)


def _build_actual_disposition_index(plan: PlanModel) -> dict[str, ActualDisposition]:
    """Build a lookup from issue ID to its actual disposition in plan state."""
    index: dict[str, ActualDisposition] = {}

    for cluster_name, raw_cluster in coerce_mapping(plan.get("clusters")).items():
        cluster = coerce_mapping(raw_cluster)
        if cluster.get("auto"):
            continue
        for fid in cluster_issue_ids(cluster):
            index[fid] = ActualDisposition(kind="clustered", cluster_name=cluster_name)

    for fid, entry in (coerce_mapping(plan.get("skipped")) or {}).items():
        if isinstance(entry, dict) and entry.get("kind") == "temporary":
            index.setdefault(fid, ActualDisposition(kind="deferred"))
        else:
            index[fid] = ActualDisposition(kind="skipped")

    return index


def _disposition_matches(intended: ReflectDisposition, actual: ActualDisposition) -> bool:
    """True when the actual plan state satisfies the intended disposition."""
    decision: str = intended.decision
    if decision == "permanent_skip":
        return actual.kind == "skipped"
    if decision == "cluster":
        return actual.kind == "clustered" and actual.cluster_name == intended.target
    return False


def _decided_dispositions(plan: PlanModel) -> list[tuple[str, dict]]:
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    dispositions = coerce_mapping(meta.get("issue_dispositions"))
    if not dispositions:
        return []
    return [
        (issue_id, disp)
        for issue_id, disp in dispositions.items()
        if disp.get("decision")
    ]


def _intended_disposition(issue_id: str, disp: dict) -> ReflectDisposition:
    raw_decision = disp.get("decision")
    decision_kind = decision_kind_or_none(raw_decision)
    if decision_kind is None:
        # Reflect only writes cluster/permanent_skip, so any other persisted
        # value is stale or hand-edited plan data. Refuse organize
        # (fail-closed) instead of casting the raw string.
        logger.warning(
            "persisted disposition for %s has unknown decision %r; refusing",
            issue_id,
            raw_decision,
        )
        raise UnknownDispositionDecision(issue_id, raw_decision)
    return ReflectDisposition(
        issue_id=issue_id,
        decision=decision_kind,
        target=str(disp.get("target") or ""),
    )


def _is_reverified_observe_auto(disp: dict, actual: ActualDisposition) -> bool:
    # Clustering a pending observe-auto issue is its re-verification as
    # genuine work (the pending entry is popped on cluster add), so a
    # clustered actual satisfies the observe-auto disposition even though
    # that disposition originally said skip.
    return (
        disp.get("decision_source") == "observe_auto"
        and actual.kind == "clustered"
    )


def validate_organize_against_dispositions(
    *,
    plan: PlanModel,
) -> list[LedgerMismatch]:
    """Check that plan mutations match the unified issue_dispositions map.

    Preferred over ``validate_organize_against_reflect_ledger`` when the
    disposition map exists.  Only checks entries with a ``decision`` field
    (i.e. entries that have been through observe auto-skip or reflect).
    """
    decided = _decided_dispositions(plan)
    if not decided:
        return []

    actuals = _build_actual_disposition_index(plan)
    unplaced = ActualDisposition(kind="unplaced")
    mismatches: list[LedgerMismatch] = []

    for issue_id, disp in decided:
        intended = _intended_disposition(issue_id, disp)
        actual = actuals.get(issue_id, unplaced)
        if _is_reverified_observe_auto(disp, actual):
            continue
        if not _disposition_matches(intended, actual):
            mismatches.append(LedgerMismatch(intended=intended, actual=actual))

    return mismatches


def validate_organize_against_reflect_ledger(
    *,
    plan: PlanModel,
    stages: dict,
) -> list[LedgerMismatch]:
    """Check that plan mutations match the reflect disposition ledger."""
    raw_ledger = coerce_mapping(stages.get("reflect")).get("disposition_ledger")
    if not raw_ledger:
        return []

    ledger: list[ReflectDisposition] = []
    for entry in raw_ledger:
        if isinstance(entry, ReflectDisposition):
            ledger.append(entry)
            continue
        raw_decision = coerce_mapping(entry).get("decision")
        if decision_kind_or_none(raw_decision) is None:
            # from_dict silently defaults unknown decisions to "cluster";
            # the ledger validator must refuse instead (fail-closed).
            logger.warning(
                "reflect ledger entry for %s has unknown decision %r; refusing",
                coerce_mapping(entry).get("issue_id"),
                raw_decision,
            )
            raise UnknownDispositionDecision(
                str(coerce_mapping(entry).get("issue_id") or ""), raw_decision
            )
        ledger.append(ReflectDisposition.from_dict(entry))
    actuals = _build_actual_disposition_index(plan)
    unplaced = ActualDisposition(kind="unplaced")

    return [
        LedgerMismatch(intended=d, actual=actuals.get(d.issue_id, unplaced))
        for d in ledger
        if not _disposition_matches(d, actuals.get(d.issue_id, unplaced))
    ]


def _promote_decisions(stages: dict) -> list[BacklogDecision]:
    reflect_data = coerce_mapping(stages.get("reflect"))
    raw_decisions = reflect_data.get("backlog_decisions", [])
    if not raw_decisions:
        return []
    decisions = [BacklogDecision.from_dict(d) for d in raw_decisions]
    return [d for d in decisions if d.decision == "promote"]


def _queued_issue_ids(plan: PlanModel) -> set[str]:
    queue_order = coerce_sequence(plan["queue_order"])
    return {issue_id for issue_id in queue_order if isinstance(issue_id, str)}


def _backlog_promotion_warning(
    decision: BacklogDecision,
    clusters: dict,
    queued_ids: set[str],
    protected_ids: set[str],
) -> str | None:
    cluster = clusters.get(decision.cluster_name)
    if cluster is None:
        return None
    member_ids = set(cluster_issue_ids(cluster)) - protected_ids
    queued_members = bool(member_ids) and member_ids.issubset(queued_ids)
    if cluster_is_active(cluster) or queued_members:
        return None
    return (
        f"Reflect requested promoting {decision.cluster_name} "
        f"but it was not promoted during organize."
    )


def validate_backlog_promotions_executed(
    *,
    plan: PlanModel,
    stages: dict,
) -> list[str]:
    """Warn when reflect requested backlog promotions that organize didn't execute.

    Returns a list of warning strings (non-blocking). Empty means all good.
    """
    promote_decisions = _promote_decisions(stages)
    if not promote_decisions:
        return []

    clusters = coerce_mapping(plan.get("clusters"))
    queued_ids = _queued_issue_ids(plan)
    protected_ids = protected_review_issue_ids(plan)
    warnings: list[str] = []
    for decision in promote_decisions:
        warning = _backlog_promotion_warning(
            decision,
            clusters,
            queued_ids,
            protected_ids,
        )
        if warning:
            warnings.append(warning)
    return warnings


__all__ = [
    "ActualDisposition",
    "LedgerMismatch",
    "UnknownDispositionDecision",
    "validate_backlog_promotions_executed",
    "validate_organize_against_dispositions",
    "validate_organize_against_reflect_ledger",
]
