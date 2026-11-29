"""Helper logic for plan resolve command workflow/triage gating."""

from __future__ import annotations

import fnmatch
import sys

from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.app.commands.resolve.apply import refuse_zero_match_resolution
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.engine._plan.constants import (
    STRATEGY_PREFIX,
    is_synthetic_id,
)
from amussis.engine._state.schema import work_items_of
from amussis.engine.plan_triage import (
    TRIAGE_IDS,
    TRIAGE_STAGE_IDS,
    TRIAGE_STAGE_PREREQUISITES,
    ProtectedIdsCorrupt,
    confirmed_triage_stage_names,
    protection_refusal_detail,
    recorded_unconfirmed_triage_stage_names,
    require_protected_review_issue_ids,
)


def check_cluster_guard(
    patterns: list[str], plan: dict, state: dict, *, stream=None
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
                if issue_id in issues and issues[issue_id].get("status") == "open"
            ]
            if len(issue_ids) == 0:
                print(
                    colorize(
                        f"\n  Cluster '{pattern}' is empty — add items before marking it done.\n",
                        "yellow",
                        stream=stream,
                    ),
                    file=stream,
                )
                print(
                    colorize(
                        f"  Use: amussis plan cluster add {pattern} <issue-id>",
                        "dim",
                        stream=stream,
                    ),
                    file=stream,
                )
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
            f"{protection_refusal_detail(exc.detail)}"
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
            "Cannot resolve protected review item(s): " + ", ".join(protected_ids)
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
    if check_cluster_guard(patterns, plan, state, stream=sys.stderr):
        raise PlanGateBlockedError(
            "Cluster guard refused the request; nothing was resolved."
        )
    refuse_protected_resolution(plan, patterns, state)
    refuse_zero_match_resolution(state, patterns, plan=plan)


def split_synthetic_patterns(
    patterns: list[str], *, state: dict | None = None
) -> tuple[list[str], list[str]]:
    """Keep persisted strategy work on the ordinary attested resolution path."""
    work_items = (work_items_of(state) or coerce_mapping(state.get("issues"))) if state else {}
    persisted_strategy = {
        pattern
        for pattern in patterns
        if state is not None
        and pattern.startswith(STRATEGY_PREFIX)
        and any(
            issue_id.startswith(pattern) or fnmatch.fnmatch(issue_id, pattern)
            for issue_id in work_items
        )
    }
    synthetic = [
        pattern
        for pattern in patterns
        if is_synthetic_id(pattern) and pattern not in persisted_strategy
    ]
    remaining = [pattern for pattern in patterns if pattern not in synthetic]
    return synthetic, remaining


def resolve_synthetic_ids(patterns: list[str]) -> tuple[list[str], list[str]]:
    """Compatibility alias for older call sites."""
    return split_synthetic_patterns(patterns)


def blocked_triage_stages(plan: dict) -> dict[str, list[str]]:
    """Return triage stages that are blocked by unmet dependencies."""
    order_set = set(coerce_sequence(plan.get("queue_order")))
    stage_names = (
        "strategize",
        "observe",
        "reflect",
        "organize",
        "enrich",
        "sense-check",
        "commit",
    )
    present_names = {
        name
        for stage_id, name in zip(TRIAGE_STAGE_IDS, stage_names, strict=False)
        if stage_id in (order_set & TRIAGE_IDS)
    }
    present_names.update(recorded_unconfirmed_triage_stage_names(coerce_mapping(plan.get("epic_triage_meta"))))
    if not present_names:
        return {}

    confirmed = confirmed_triage_stage_names(coerce_mapping(plan.get("epic_triage_meta")))

    blocked: dict[str, list[str]] = {}
    for stage_id, name in zip(TRIAGE_STAGE_IDS, stage_names, strict=False):
        if name not in present_names or name in confirmed:
            continue
        unmet = [
            prerequisite.stage_name
            for prerequisite in TRIAGE_STAGE_PREREQUISITES.get(name, ())
            if prerequisite.stage_name in present_names and prerequisite.stage_name not in confirmed
        ]
        if unmet:
            blocked[stage_id] = [f"triage::{unmet[-1]}"]
    return blocked


__all__ = [
    "blocked_triage_stages",
    "check_cluster_guard",
    "preflight_real_patterns",
    "refuse_protected_resolution",
    "resolve_synthetic_ids",
    "split_synthetic_patterns",
]
