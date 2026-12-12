"""Auto-complete action steps from fixed resolve evidence."""

from __future__ import annotations

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence


def _fixed_resolved_ids(plan: PlanModel) -> set[str]:
    """Return IDs with a recorded fixed resolve, including legacy entries.

    Legacy unification (Q8): a resolve entry with no detail, an empty
    detail dict, or detail without a ``status`` key is a legacy fixed
    record. An explicit non-fixed status (wontfix/false_positive/…) is
    never fixed evidence.
    """
    fixed_ids: set[str] = set()
    for entry in plan.get("execution_log") or []:
        if not isinstance(entry, dict) or entry.get("action") != "resolve":
            continue
        detail = entry.get("detail")
        if isinstance(detail, dict) and detail.get("status") not in (None, Status.FIXED):
            continue
        issue_ids = entry.get("issue_ids")
        if isinstance(issue_ids, list):
            fixed_ids.update(
                issue_id for issue_id in issue_ids if isinstance(issue_id, str)
            )
    return fixed_ids


def _ref_matches_fixed(ref: str, fixed_ids: set[str]) -> bool:
    """Exact-id match, plus boundary-suffix match for short refs (Q8).

    A short ref (trailing id segment or summary hash) matches a fixed id
    only at a ``::`` boundary: ``gone1`` matches ``review::done::gone1``
    and ``legacy::fixed`` matches ``review::legacy::fixed``, but a bare
    substring suffix (``123`` inside ``abc123``) never matches. Full refs
    must match exactly.
    """
    if ref in fixed_ids:
        return True
    if "::" in ref:
        return any(issue_id.endswith("::" + ref) for issue_id in fixed_ids)
    return any(
        issue_id.rsplit("::", 1)[-1] == ref for issue_id in fixed_ids
    )


def auto_complete_steps(
    plan: PlanModel,
    *,
    resolved_refs: set[str] | None = None,
    open_refs: set[str] | None = None,
) -> list[str]:
    """Mark steps done when every issue ref has a fixed resolve record.

    A skipped issue is deliberately absent from ``queue_order``, but its work
    has not been completed.  A disposition, queue change, or workflow event is
    therefore not enough to complete a referenced action step.

    ``resolved_refs``/``open_refs`` let callers match review summary hashes as
    well as issue IDs.

    Returns list of human-readable messages for completed steps.
    """
    messages: list[str] = []
    fixed_ids = _fixed_resolved_ids(plan)

    for name, cluster in coerce_mapping(plan["clusters"]).items():
        for i, step in enumerate(coerce_sequence(cluster.get("action_steps"))):
            if not isinstance(step, dict) or step.get("done"):
                continue
            refs = coerce_sequence(step.get("issue_refs"))
            if not refs:
                continue
            if resolved_refs is not None and not any(
                ref in resolved_refs for ref in refs
            ):
                continue
            if open_refs is not None:
                all_fixed = all(ref not in open_refs for ref in refs)
            else:
                all_fixed = all(_ref_matches_fixed(ref, fixed_ids) for ref in refs)
            if all_fixed:
                step["done"] = True
                messages.append(
                    f"  Step {i + 1} of '{name}' auto-completed: {step.get('title', '')}"
                )
    return messages


__all__ = ["auto_complete_steps"]
