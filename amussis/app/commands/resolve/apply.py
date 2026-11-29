"""State-application helpers for resolve command flows."""

from __future__ import annotations

import argparse
import logging
import sys

from amussis import state as state_mod
from amussis.app.commands.helpers.query import (
    write_query_best_effort as _write_query_best_effort,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._state.resolution import match_issues
from amussis.engine._state.schema import work_items_of
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.base.exception_sets import PlanGateBlockedError, UsageError

from .messages import no_match_message
from .plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
    load_resolve_plan_access,
)
from .selection import ResolveQueryContext

_logger = logging.getLogger(__name__)

def _try_expand_cluster(
    pattern: str,
    *,
    plan_access: ResolvePlanAccess | None = None,
) -> list[str] | None:
    """If pattern matches a cluster name, return its issue IDs."""
    resolved_plan_access = plan_access or load_resolve_plan_access()
    plan = resolved_plan_access.usable_plan(
        behavior="Cluster-name pattern expansion is disabled until plan loading succeeds.",
    )
    if plan is None:
        _logger.debug(
            "cluster expansion skipped for %r because no usable living plan is available",
            pattern,
        )
        return None
    cluster = coerce_mapping(coerce_mapping(plan.get("clusters")).get(pattern))
    issue_ids = coerce_sequence(cluster.get("issue_ids"))
    if cluster and issue_ids:
        return list(issue_ids)


def _pattern_matches_nothing(
    state: dict,
    pattern: str,
    *,
    status_filter: str,
    plan_access: ResolvePlanAccess,
) -> bool:
    """Return True when *pattern* matches no issue, for the warning list.

    Feeds :func:`_resolve_all_patterns`'s "no open issues matching" warning.
    The mixed ``plan resolve`` preflight does *not* use this: an already
    ``fixed``/``wontfix`` match or a suppressed cluster member still counts
    as a match here while resolving nothing, so the preflight uses the
    separate :func:`_pattern_has_eligible_target`.
    """
    matched_ids = {
        issue["id"]
        for issue in match_issues(state, pattern, status_filter=status_filter)
    }
    if not matched_ids and _try_expand_cluster(pattern, plan_access=plan_access):
        # A cluster name is a real match target, not a typo.
        matched_ids = {pattern}
    return not matched_ids


def _pattern_has_eligible_target(
    state: dict,
    pattern: str,
    *,
    plan_access: ResolvePlanAccess,
) -> bool:
    """Return True when *pattern* would resolve at least one issue as fixed.

    Mirrors ``_resolve_all_patterns`` + ``_resolve_matches`` for
    ``status="fixed"``: a cluster name resolves its members (suppressed and
    non-open members are skipped), any other pattern resolves its matches
    whose status is ``open`` or ``auto_resolved``. This is deliberately
    separate from :func:`_pattern_matches_nothing`, which feeds the
    "no open issues matching" warning and keeps its own derivation.
    """
    cluster_ids = _try_expand_cluster(pattern, plan_access=plan_access)
    if cluster_ids:
        issues = work_items_of(state)
        for issue_id in cluster_ids:
            issue = issues.get(issue_id)
            if not isinstance(issue, dict) or issue.get("suppressed"):
                continue
            if issue.get("status") in {"open", "auto_resolved"}:
                return True
        return False
    matched = match_issues(state, pattern, status_filter="all")
    return any(
        issue.get("status") in {"open", "auto_resolved"} for issue in matched
    )


def refuse_zero_match_resolution(
    state: dict,
    patterns: list[str],
    *,
    plan: dict | None,
) -> None:
    """Raise the same zero-match ``UsageError`` ``cmd_resolve`` raises.

    ``plan resolve`` is ``status=fixed`` with an attestation. The refusal
    fires only when *no* pattern has an eligible fixed target — a typo, an
    already-``fixed`` id, or a cluster whose members are all suppressed or
    resolved. A batch where one pattern resolves and another is a typo keeps
    the union semantics (resolve the matches, warn about the typo), exactly
    as the all-real path does.
    """
    if not patterns:
        return
    plan_access = ResolvePlanAccess(
        plan=plan,
        degraded=False,
        error_kind=None,
        warning_state=DegradedPlanWarningState(),
    )
    if not any(
        _pattern_has_eligible_target(state, pattern, plan_access=plan_access)
        for pattern in patterns
    ):
        raise UsageError(
            no_match_message(argparse.Namespace(status="fixed", patterns=patterns))
        )


def _resolve_all_patterns(
    state: dict,
    args: argparse.Namespace,
    *,
    attestation: str | None,
    plan_access: ResolvePlanAccess | None = None,
) -> list[str]:
    all_resolved: list[str] = []
    resolved_plan_access = plan_access or load_resolve_plan_access()
    plan = resolved_plan_access.plan if isinstance(resolved_plan_access.plan, dict) else None
    try:
        protected_ids = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Protected review holds are unreadable; nothing was resolved. "
            f"{protection_refusal_detail(exc.detail)}"
        )
    # Precompute each pattern's match set against the pre-mutation state.
    # Deriving zero-match from what ``resolve_issues`` returns inside the loop
    # is wrong twice over: it mutates state pattern by pattern, so an
    # overlapping batch (``resolve "smells::*" "smells::src/a.py::x"``) reports
    # the literal as unmatched after the glob already fixed it, and a cluster
    # name never appears in ``match_issues`` at all even though expansion
    # resolves its members.
    status_filter = (
        "all"
        if args.status == "open"
        or (args.status == "fixed" and bool(attestation))
        else "open"
    )
    zero_match: list[str] = []
    for pattern in args.patterns:
        if _pattern_matches_nothing(
            state,
            pattern,
            status_filter=status_filter,
            plan_access=resolved_plan_access,
        ):
            zero_match.append(pattern)

        # Check if pattern is a cluster name — expand to member IDs
        cluster_ids = _try_expand_cluster(pattern, plan_access=resolved_plan_access)
        if cluster_ids:
            for fid in cluster_ids:
                if fid in protected_ids:
                    continue
                resolved = state_mod.resolve_issues(
                    state,
                    fid,
                    args.status,
                    args.note,
                    attestation=attestation,
                    reattribute_auto_resolved=(
                        args.status == "fixed" and bool(attestation)
                    ),
                )
                all_resolved.extend(resolved)
            continue

        if pattern in protected_ids:
            continue
        resolved = state_mod.resolve_issues(
            state,
            pattern,
            args.status,
            args.note,
            attestation=attestation,
            reattribute_auto_resolved=args.status == "fixed" and bool(attestation),
        )
        all_resolved.extend(resolved)

    if zero_match and all_resolved:
        # Union semantics are deliberate: one bad pattern must not discard the
        # patterns that did match. Report the ones that matched nothing so a
        # script driving a batch can tell a typo from a completed fix. When the
        # whole batch matched nothing, ``cmd_resolve`` raises the same sentence
        # as a usage error; printing here too would duplicate it.
        status_label = "resolved" if args.status == "open" else "open"
        print(
            f"Warning: no {status_label} issues matching: "
            f"{' '.join(zero_match)}",
            file=sys.stderr,
        )
    return all_resolved


def _write_resolve_query_entry(context: ResolveQueryContext) -> None:
    scores = state_mod.score_snapshot(context.state)
    _write_query_best_effort(
        {
            "command": "resolve",
            "patterns": context.patterns,
            "status": context.status,
            "resolved": context.resolved,
            "count": len(context.resolved),
            "next_command": context.next_command,
            "overall_score": scores.overall,
            "objective_score": scores.objective,
            "strict_score": scores.strict,
            "verified_strict_score": scores.verified,
            "prev_overall_score": context.prev_overall,
            "prev_objective_score": context.prev_objective,
            "prev_strict_score": context.prev_strict,
            "prev_verified_strict_score": context.prev_verified,
            "attestation": context.attestation,
            "narrative": context.narrative,
        },
        context="resolve query payload update",
    )
