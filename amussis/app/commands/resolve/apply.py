"""State-application helpers for resolve command flows."""

from __future__ import annotations

import argparse
import contextlib
import copy
import io
import logging
import sys

from amussis import state as state_mod
from amussis.app.commands.helpers.query import (
    write_query_best_effort as _write_query_best_effort,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.state_ops import match_issues
from amussis.state_score_snapshot import measured_score_snapshot
from amussis.state_io import work_items_of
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
    return None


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
            if issue.get("status") in {Status.OPEN, Status.AUTO_RESOLVED}:
                return True
        return False
    matched = match_issues(state, pattern, status_filter="all")
    return any(
        issue.get("status") in {Status.OPEN, Status.AUTO_RESOLVED} for issue in matched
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


def _locked_protected_ids(
    state: dict,
    *,
    plan_access: ResolvePlanAccess,
) -> set[str]:
    """Return the protected review ids of the document being written.

    ``cmd_resolve`` loads plan access before the state lock for degraded-mode
    warnings and cluster expansion, so that snapshot must not decide which
    items the write may touch: a ``plan protect`` committing in between is
    invisible to it and the resolve would auto-resolve a pinned item. The
    mutator runs with the lock held and the plan embedded in *state*, so that
    copy is authoritative whenever it is present.

    *plan_access* is only a fallback for direct callers that hand in a state
    without a plan. A degraded load's salvaged ids are unioned in, so a plan
    the loader could not validate still cannot lose a hold.
    """
    plan = state.get("plan")
    usable = plan if isinstance(plan, dict) else None
    if usable is None and isinstance(plan_access.plan, dict):
        usable = plan_access.plan
    try:
        protected_ids = require_protected_review_issue_ids(usable)
        if plan_access.degraded and isinstance(plan_access.plan, dict):
            protected_ids |= require_protected_review_issue_ids(plan_access.plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Protected review holds are unreadable; nothing was resolved. "
            f"{protection_refusal_detail(exc.detail)}"
        ) from exc
    return protected_ids


def _state_plan_access(
    state: dict,
    plan_access: ResolvePlanAccess,
) -> ResolvePlanAccess:
    """Return plan access backed by the locked document's embedded plan.

    ``cmd_resolve`` loads the plan before the state lock for degraded-mode
    warnings and cluster expansion, so that snapshot can be stale: a
    concurrent ``plan protect`` or cluster edit commits to the embedded plan
    the lock hands us. Cluster-name expansion must read that locked copy so a
    pattern cannot touch a member the locked cluster no longer lists.

    When the document has no embedded plan (direct callers, legacy shapes),
    the caller's access -- including its degraded fallback -- stays in charge.
    """
    plan = state.get("plan")
    if not isinstance(plan, dict):
        return plan_access
    return ResolvePlanAccess(
        plan=plan,
        degraded=False,
        error_kind=None,
        warning_state=plan_access.warning_state,
    )


def _resolve_status_filter(args: argparse.Namespace, attestation: str | None) -> str:
    if args.status == Status.OPEN or (
        args.status == Status.FIXED and bool(attestation)
    ):
        return "all"
    return Status.OPEN


def _pattern_target_ids(
    cluster_ids: list[str] | None, pattern: str, protected_ids: set[str]
) -> list[str]:
    if cluster_ids:
        return cluster_ids
    if pattern in protected_ids:
        return []
    return [pattern]


def _resolve_issue_ids(
    state: dict,
    args: argparse.Namespace,
    issue_ids: list[str],
    *,
    attestation: str | None,
    protected_ids: set[str],
) -> list[str]:
    reattribute = args.status == Status.FIXED and bool(attestation)
    verdict_reason = getattr(args, "verdict_reason", None)
    resolved_ids: list[str] = []
    for fid in issue_ids:
        if fid in protected_ids:
            continue
        resolved_ids.extend(
            state_mod.resolve_issues(
                state,
                fid,
                args.status,
                args.note,
                attestation=attestation,
                reattribute_auto_resolved=reattribute,
                verdict_reason=verdict_reason,
            )
        )
    return resolved_ids


def _resolve_all_patterns(
    state: dict,
    args: argparse.Namespace,
    *,
    attestation: str | None,
    plan_access: ResolvePlanAccess | None = None,
    protected_ids: set[str] | None = None,
) -> list[str]:
    all_resolved: list[str] = []
    fallback_plan_access = plan_access or load_resolve_plan_access()
    if protected_ids is None:
        protected_ids = _locked_protected_ids(state, plan_access=fallback_plan_access)
    resolved_plan_access = _state_plan_access(state, fallback_plan_access)
    status_filter = _resolve_status_filter(args, attestation)
    zero_match: list[str] = []
    for pattern in args.patterns:
        if _pattern_matches_nothing(
            state,
            pattern,
            status_filter=status_filter,
            plan_access=resolved_plan_access,
        ):
            zero_match.append(pattern)
        cluster_ids = _try_expand_cluster(pattern, plan_access=resolved_plan_access)
        target_ids = _pattern_target_ids(cluster_ids, pattern, protected_ids)
        all_resolved.extend(
            _resolve_issue_ids(
                state,
                args,
                target_ids,
                attestation=attestation,
                protected_ids=protected_ids,
            )
        )

    if zero_match and all_resolved:
        status_label = "resolved" if args.status == Status.OPEN else "open"
        print(
            f"Warning: no {status_label} issues matching: "
            f"{' '.join(zero_match)}",
            file=sys.stderr,
        )
    return all_resolved


def preflight_resolve_state(
    state: dict,
    args: argparse.Namespace,
    *,
    attestation: str | None,
    run_guards,
    plan_access: ResolvePlanAccess | None = None,
) -> None:
    """Run every refusal guard against a preview before any mutating load."""
    if plan_access is None:
        plan_access = ResolvePlanAccess(
            plan=None, degraded=False, error_kind=None,
            warning_state=DegradedPlanWarningState(),
        )
    warning_state = getattr(plan_access, "warning_state", None)
    warned_before = getattr(warning_state, "warned", None)
    preview_state = copy.deepcopy(state)
    stdout, stderr = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            protected_ids = _locked_protected_ids(
                preview_state, plan_access=plan_access
            )
            run_guards(
                preview_state, args, plan_access=plan_access,
                protected_ids=protected_ids, read_only_config=True,
            )
            if not _resolve_all_patterns(
                preview_state, args, attestation=attestation,
                plan_access=plan_access, protected_ids=protected_ids,
            ):
                raise UsageError(no_match_message(args))
    except BaseException:
        sys.stdout.write(stdout.getvalue())
        sys.stderr.write(stderr.getvalue())
        raise
    else:
        if warning_state is not None and warned_before is not None:
            warning_state.warned = warned_before


def _write_resolve_query_entry(context: ResolveQueryContext) -> None:
    # Measured for the persisted payload: resolve mutates records but does
    # not re-measure, so stored placeholders on an incomplete-only state
    # must not be re-asserted into query.json. Prev fields stay raw.
    scores = measured_score_snapshot(context.state)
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
