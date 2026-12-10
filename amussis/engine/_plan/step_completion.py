"""Auto-complete action steps from fixed resolve evidence."""

from __future__ import annotations

from amussis.base.enums import Status
from amussis.engine._plan.schema import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence


def _fixed_resolved_ids(plan: PlanModel) -> set[str]:
    """Return IDs with a recorded fixed resolve, including legacy entries."""
    fixed_ids: set[str] = set()
    for entry in plan.get("execution_log") or []:
        if not isinstance(entry, dict) or entry.get("action") != "resolve":
            continue
        detail = entry.get("detail")
        if isinstance(detail, dict) and detail.get("status") != Status.FIXED:
            continue
        issue_ids = entry.get("issue_ids")
        if isinstance(issue_ids, list):
            fixed_ids.update(
                issue_id for issue_id in issue_ids if isinstance(issue_id, str)
            )
    return fixed_ids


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
                all_fixed = all(
                    any(
                        issue_id.endswith(ref) or issue_id == ref
                        for issue_id in fixed_ids
                    )
                    for ref in refs
                )
            if all_fixed:
                step["done"] = True
                messages.append(
                    f"  Step {i + 1} of '{name}' auto-completed: {step.get('title', '')}"
                )
    return messages


__all__ = ["auto_complete_steps"]
