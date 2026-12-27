"""Gate helpers for organize-stage validation.

Each helper returns the value the organize stage needs — the manual cluster
names, the normalized report, ``True`` for a cleared gate — or raises the
refusal that stands in its way. Nothing here prints: a refusal that lands on
stdout with exit 0 is indistinguishable from progress to the agent driving
``plan triage``, so the reason travels on the exception and the CLI writes it
to stderr.
"""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import safe_display

from amussis.engine.plan_triage import manual_clusters_with_issues
from amussis.engine.plan_triage import (
    unclustered_review_issues,
    unenriched_clusters,
)
from amussis.engine.plan_triage import (
    UnknownDispositionDecision,
    validate_organize_against_dispositions,
    validate_organize_against_reflect_ledger,
)
from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.helpers.execution_log import count_log_activity_since

from .refusals import refuse_blocked, refuse_usage

_CLUSTER_REMEDIATION = (
    '    amussis plan cluster create <name> --description "..."\n'
    "    amussis plan cluster add <name> <issue-patterns>"
)


def _manual_cluster_names(
    plan: dict,
    *,
    open_review_ids: set[str] | None = None,
) -> list[str]:
    """Manual clusters with issues, optionally narrowed to open review IDs.

    Non-raising core of :func:`_manual_clusters_or_error`; the dashboard
    uses it on the same scoped plan + open IDs the organize gate uses, so
    both derive their cluster counts from identical filtering.
    """
    manual_clusters = manual_clusters_with_issues(plan)
    if open_review_ids is None:
        return manual_clusters
    clusters = coerce_mapping(plan.get("clusters"))
    return [
        name for name in manual_clusters
        if open_review_ids.intersection(cluster_issue_ids(clusters[name]))
    ]


def _manual_clusters_or_error(
    plan: dict,
    *,
    open_review_ids: set[str] | None = None,
) -> list[str]:
    """Return the manual clusters organize may work with, or refuse."""
    manual_clusters = _manual_cluster_names(plan, open_review_ids=open_review_ids)
    if manual_clusters:
        return manual_clusters
    if open_review_ids is not None and not open_review_ids:
        return []
    any_clusters = [
        name for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if cluster_issue_ids(cluster)
    ]
    if any_clusters:
        header = (
            "Cannot organize: no manual clusters cover the open review issues."
            if open_review_ids is not None
            else "Cannot organize: only auto-clusters exist."
        )
        detail = "  Create manual clusters that group issues by root cause:\n"
    else:
        header = "Cannot organize: no clusters with issues exist."
        detail = ""
    raise refuse_blocked(f"{header}\n{detail}{_CLUSTER_REMEDIATION}")


def _enrichment_gaps_or_error(
    gaps: list[tuple[str, list[str]]],
    *,
    header: str,
    remediation: str,
) -> bool:
    """Return True when clusters are enriched, or refuse with the gap listing.

    The refusal is ``header``, one indented ``name: missing ...`` row per gap,
    then ``remediation``; callers own both fixed blocks and start
    ``remediation`` with a newline when a blank line belongs after the rows.
    """
    if not gaps:
        return True
    rows = "\n".join(
        f"    {safe_display(name, limit=0)}: missing {', '.join(missing)}"
        for name, missing in gaps
    )
    raise refuse_blocked(f"{header}\n{rows}\n{remediation}")


def _clusters_enriched_or_error(plan: dict, state: dict | None = None) -> bool:
    """Require every cluster to carry a description and action steps."""
    gaps = unenriched_clusters(plan, state)
    return _enrichment_gaps_or_error(
        gaps,
        header=f"Cannot organize: {len(gaps)} cluster(s) need enrichment.",
        remediation=(
            "\n  Each cluster needs a description and action steps:\n"
            '    amussis plan cluster update <name> --description "what this cluster addresses"'
            ' --steps "step 1" "step 2"'
        ),
    )


def _unclustered_review_issues_or_error(plan: dict, state: dict) -> bool:
    """Require every open review issue to sit in a manual cluster."""
    unclustered = unclustered_review_issues(plan, state)
    if not unclustered:
        return True
    listing = "\n".join(
        f"    {safe_display(fid.rsplit('::', 2)[-2] if '::' in fid else fid, limit=0)}"
        for fid in unclustered[:10]
    )
    overflow = (
        f"\n    ... and {len(unclustered) - 10} more" if len(unclustered) > 10 else ""
    )
    raise refuse_blocked(
        f"Cannot organize: {len(unclustered)} review issue(s) have no cluster.\n"
        f"{listing}{overflow}\n"
        "\n"
        "  Every review issue needs an action plan. Either:\n"
        "    1. Add to a cluster: amussis plan cluster add <name> <pattern>\n"
        '    2. Wontfix it: amussis plan skip --permanent <pattern> --note "reason" --attest "..."'
    )


def _organize_report_or_error(report: str | None) -> str:
    """Return the organize report, or refuse on a missing one."""
    if not report or not report.strip():
        raise refuse_usage(
            "--report is required for --stage organize.\n"
            "  Summarize your prioritized organization:\n"
            "  - Did you defer contradictory issues before clustering?\n"
            "  - What clusters did you create and why?\n"
            "  - Explicit priority ordering: which cluster 1st, 2nd, 3rd and why?\n"
            "  - What depends on what? What unblocks the most?"
        )
    return report


def _validate_organize_against_ledger_or_error(
    *,
    plan: dict,
    stages: dict,
) -> bool:
    """Refuse organize when plan state diverges from the reflect plan."""
    try:
        mismatches = validate_organize_against_dispositions(plan=plan)
        if not mismatches:
            mismatches = validate_organize_against_reflect_ledger(
                plan=plan,
                stages=stages,
            )
    except UnknownDispositionDecision as exc:
        raise refuse_blocked(
            f"Cannot organize: persisted disposition for "
            f"{safe_display(exc.issue_id.rsplit('::', 1)[-1], limit=0)} "
            f"has unknown decision "
            f"{safe_display(str(exc.raw_decision), limit=0)} "
            f"(expected cluster/permanent_skip).\n"
            "\n"
            "  Re-run reflect to rewrite the ledger, or fix the persisted "
            "disposition in the embedded plan in state.json."
        ) from exc
    if not mismatches:
        return True

    listing = "\n".join(
        f"    {safe_display(mismatch.issue_id.rsplit('::', 1)[-1], limit=0)}: reflect said "
        f'{safe_display(mismatch.expected_decision, limit=0)} '
        f'"{safe_display(mismatch.expected_target, limit=0)}", but '
        f"{safe_display(mismatch.actual_state, limit=0)}"
        for mismatch in mismatches[:10]
    )
    overflow = f"\n    ... and {len(mismatches) - 10} more" if len(mismatches) > 10 else ""
    raise refuse_blocked(
        f"Cannot organize: {len(mismatches)} issue(s) diverge from the reflect plan.\n"
        f"{listing}{overflow}\n"
        "\n"
        "  Fix the plan to match the reflect ledger, or re-run reflect to update dispositions."
    )

_CLUSTER_OP_KEYS = ("cluster_create", "cluster_add", "cluster_update", "cluster_remove")


def _reflect_window_start(stages: dict) -> str:
    """Earliest reflect-record timestamp for this triage cycle.

    Re-recording reflect bumps ``timestamp`` on every attempt; the organize
    ops window must start at the first record so cluster work logged after
    the original blueprint is not erased by a re-record. Falls back
    to the stage timestamp for plans recorded before ``first_recorded_at``.
    """
    reflect_stage = coerce_mapping(stages.get("reflect"))
    candidates = [
        str(reflect_stage.get(key) or "")
        for key in ("first_recorded_at", "timestamp")
    ]
    present = [candidate for candidate in candidates if candidate]
    return min(present) if present else ""


def _cluster_ops_since_reflect(
    plan: dict,
    stages: dict,
    manual_count: int,
) -> tuple[int, int] | None:
    """Return ``(logged, needed)`` cluster operations since reflect.

    Needed is at least 3 and at least one per manual cluster. Returns None
    when reflect carries no timestamp to count from. Single source for the
    organize gate and the dashboard so the two can never disagree.
    """
    reflect_ts = _reflect_window_start(stages)
    if not reflect_ts:
        return None
    activity = count_log_activity_since(plan, reflect_ts)
    logged = sum(activity.get(key, 0) for key in _CLUSTER_OP_KEYS)
    return logged, max(3, manual_count)


__all__ = [
    "_cluster_ops_since_reflect",
    "_clusters_enriched_or_error",
    "_enrichment_gaps_or_error",
    "_manual_cluster_names",
    "_manual_clusters_or_error",
    "_organize_report_or_error",
    "_reflect_window_start",
    "_unclustered_review_issues_or_error",
    "_validate_organize_against_ledger_or_error",
]
