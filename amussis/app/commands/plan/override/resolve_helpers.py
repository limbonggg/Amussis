"""Helper logic for plan resolve command workflow/triage gating."""

from __future__ import annotations

import sys

from amussis.base.enums import Status
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.helpers.patterns import resolve_ids_from_patterns
from amussis.app.commands.resolve.apply import refuse_zero_match_resolution
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.state_io import work_items_of
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)


def _cluster_guard_remedy(pattern: str, *, stream) -> str:
    first = colorize(
        f"\n  Cluster '{pattern}' is empty — add items before marking it done.\n",
        "yellow",
        stream=stream,
    )
    second = colorize(
        f"  Use: amussis plan cluster add {pattern} <issue-id>",
        "dim",
        stream=stream,
    )
    return f"{first}\n{second}\n"


def check_cluster_guard(
    patterns: list[str],
    plan: dict,
    state: dict,
    *,
    stream=None,
    remedy_out: list[str] | None = None,
) -> bool:
    """Return True when a cluster-name resolve should be blocked.

    *stream* defaults to stdout, matching the ordinary command path; the
    mixed-batch preflight passes stderr so a refusal keeps stdout empty.
    """
    if stream is None:
        stream = sys.stdout
    clusters = coerce_mapping(plan.get("clusters"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    for pattern in patterns:
        if pattern in clusters:
            cluster = clusters[pattern]
            issue_ids = [
                issue_id
                for issue_id in cluster_issue_ids(cluster)
                if issue_id in issues and issues[issue_id].get("status") == Status.OPEN
            ]
            if len(issue_ids) == 0:
                remedy = _cluster_guard_remedy(pattern, stream=stream)
                print(remedy, end="", file=stream)
                if remedy_out is not None:
                    remedy_out.append(remedy)
                return True
    return False


def refuse_protected_resolution(plan: dict, patterns: list[str], state: dict) -> None:
    """Raise the plan-resolve protected-id refusal, or return.

    Shared by the ordinary real-pattern gate and the mixed-batch preflight so
    both name the same held ids with the same message and exit code.
    """
    try:
        protected_set = require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Cannot resolve protected review item(s): "
            f"{protection_refusal_detail(exc.detail)}",
            details={"gate": "protected_review"},
        ) from exc
    protected_ids = sorted(
        set(
            resolve_ids_from_patterns(
                state, patterns, plan=plan, status_filter="all"
            )
        )
        & protected_set
    )
    if protected_ids:
        raise PlanGateBlockedError(
            "Cannot resolve protected review item(s): " + ", ".join(protected_ids),
            details={"gate": "protected_review"},
        )


def preflight_real_patterns(
    plan: dict, patterns: list[str], *, state: dict | None
) -> None:
    """Refuse the real half of a mixed batch before the synthetic finalize.

    Runs inside the plan lock against the pre-purge document. The three
    refusals are the real half's own: the empty-cluster guard, a protected
    review id, and a batch that matches nothing. Raising here is what makes a
    mixed batch all-or-nothing — no synthetic id is purged, logged, saved, or
    printed, and ``plan.json`` stays byte-identical.
    """
    if not patterns or not isinstance(state, dict):
        return
    remedies: list[str] = []
    if check_cluster_guard(
        patterns, plan, state, stream=sys.stderr, remedy_out=remedies
    ):
        raise PlanGateBlockedError(
            "Cluster guard refused the request; nothing was resolved.",
            details={"gate": "cluster", "remedy": "".join(remedies).strip()},
        )
    refuse_protected_resolution(plan, patterns, state)
    refuse_zero_match_resolution(state, patterns, plan=plan)


__all__ = [
    "check_cluster_guard",
    "preflight_real_patterns",
    "refuse_protected_resolution",
]
