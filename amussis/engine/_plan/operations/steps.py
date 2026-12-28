"""Parse and format numbered-steps text files for ActionStep data."""

from __future__ import annotations

import re
from typing import cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import ActionStep, PlanModel

_STEP_HEADER_RE = re.compile(r"^(\d+)\.\s+(.+)$")
_REFS_RE = re.compile(r"^\s*Refs?:\s*(.+)$", re.IGNORECASE)


def _flush_step(
    *,
    steps: list[ActionStep],
    current: ActionStep | None,
    detail_lines: list[str],
) -> tuple[ActionStep | None, list[str]]:
    """Finalize current step into ``steps`` and reset parser state."""
    if current is None:
        return None, []
    detail = "\n".join(detail_lines).strip()
    if detail:
        current["detail"] = detail
    steps.append(current)
    return None, []


def _consume_indented_line(
    line: str,
    *,
    current: ActionStep,
    detail_lines: list[str],
) -> None:
    """Parse an indented line as either refs metadata or detail text."""
    ref_match = _REFS_RE.match(line)
    if ref_match:
        refs = [ref.strip() for ref in ref_match.group(1).split(",") if ref.strip()]
        current.setdefault("issue_refs", []).extend(refs)
        return
    detail_lines.append(line.strip())


def _format_step_lines(index: int, step: object) -> list[str]:
    """Render a single step block into numbered text lines."""
    if not isinstance(step, dict):
        return [""]

    lines: list[str] = []
    title = step.get("title", "")
    done = step.get("done", False)
    prefix = "[x] " if done else ""
    lines.append(f"{index}. {prefix}{title}")

    detail = step.get("detail", "")
    if detail:
        for detail_line in detail.splitlines():
            lines.append(f"   {detail_line}")

    refs = coerce_sequence(step.get("issue_refs"))
    if refs:
        lines.append(f"   Refs: {', '.join(refs)}")

    lines.append("")
    return lines


def _step_title_from_header(line: str) -> str | None:
    match = _STEP_HEADER_RE.match(line)
    if match is None:
        return None
    return match.group(2).strip()


def _consume_non_header_line(
    line: str,
    *,
    current: ActionStep,
    detail_lines: list[str],
) -> None:
    if line and (line[0] == " " or line[0] == "\t"):
        _consume_indented_line(line, current=current, detail_lines=detail_lines)
        return
    if line.strip() == "" and detail_lines:
        detail_lines.append("")


def parse_steps_file(text: str) -> list[ActionStep]:
    """Parse a numbered-steps text format into ActionStep dicts.

    Format::

        1. Step title here
           Detail lines indented by 2+ spaces.
           More detail.
           Refs: abc123, def456

        2. Another step
           Its detail block.
    """
    steps: list[ActionStep] = []
    current: ActionStep | None = None
    detail_lines: list[str] = []

    for line in text.splitlines():
        title = _step_title_from_header(line)
        if title is not None:
            current, detail_lines = _flush_step(
                steps=steps,
                current=current,
                detail_lines=detail_lines,
            )
            current = {"title": title}
            continue

        if current is None:
            continue

        _consume_non_header_line(
            line,
            current=current,
            detail_lines=detail_lines,
        )

    current, detail_lines = _flush_step(
        steps=steps,
        current=current,
        detail_lines=detail_lines,
    )
    return steps


def format_steps(steps: list[ActionStep]) -> str:
    """Format ActionStep dicts into numbered-steps text."""
    lines: list[str] = []
    for i, step in enumerate(steps, 1):
        lines.extend(_format_step_lines(i, step))
    return "\n".join(lines)


def normalize_step(step: ActionStep) -> ActionStep:
    """Return a shallow ActionStep copy for callers that normalize step payloads."""
    return cast(ActionStep, dict(step))


def step_summary(step: ActionStep) -> str:
    """Return a one-line summary for a structured step."""
    return step.get("title", "")


def _is_fixed_resolve_detail(detail: object) -> bool:
    if not isinstance(detail, dict):
        return True
    return detail.get("status") in (None, Status.FIXED)


def _resolve_entry_issue_ids(entry: object) -> list[str]:
    if not isinstance(entry, dict) or entry.get("action") != "resolve":
        return []
    if not _is_fixed_resolve_detail(entry.get("detail")):
        return []
    issue_ids = entry.get("issue_ids")
    if not isinstance(issue_ids, list):
        return []
    return [issue_id for issue_id in issue_ids if isinstance(issue_id, str)]


def _fixed_resolved_ids(plan: PlanModel) -> set[str]:
    """Return IDs with a recorded fixed resolve, including legacy entries.

    Legacy unification: a resolve entry with no detail, an empty
    detail dict, or detail without a ``status`` key is a legacy fixed
    record. An explicit non-fixed status (wontfix/false_positive/…) is
    never fixed evidence.
    """
    fixed_ids: set[str] = set()
    for entry in plan.get("execution_log") or []:
        fixed_ids.update(_resolve_entry_issue_ids(entry))
    return fixed_ids


_OCCURRENCE_SUFFIX_RE = re.compile(r"#\d+$")


def _strip_occurrence(segment: str) -> str:
    """Drop a trailing occurrence suffix (``#2``) from one id segment."""
    return _OCCURRENCE_SUFFIX_RE.sub("", segment)


def _ref_matches_fixed(ref: str, fixed_ids: set[str]) -> bool:
    """Exact-id match, plus boundary-suffix match for short refs.

    A short ref (trailing id segment or summary hash) matches a fixed id
    only at a ``::`` boundary: ``gone1`` matches ``review::done::gone1``
    and ``legacy::fixed`` matches ``review::legacy::fixed``, but a bare
    substring suffix (``123`` inside ``abc123``) never matches. Full refs
    must match exactly. A trailing occurrence suffix (``#N``) strips
    before the last-segment compare, so the bare semantic name ``os``
    matches the fixed ``...::os#2`` record; the ``::`` boundary rule is
    unchanged (``s`` still never matches ``os#2``).
    """
    if ref in fixed_ids:
        return True
    stripped_ref = _strip_occurrence(ref.rsplit("::", 1)[-1]) if "::" in ref else _strip_occurrence(ref)
    if "::" in ref:
        return any(
            issue_id.endswith("::" + ref)
            or _strip_occurrence(issue_id).endswith("::" + _strip_occurrence(ref))
            for issue_id in fixed_ids
        )
    return any(
        _strip_occurrence(issue_id.rsplit("::", 1)[-1]) == stripped_ref
        for issue_id in fixed_ids
    )


def _refs_are_fixed(
    refs: list[str],
    fixed_ids: set[str],
    resolved_refs: set[str] | None,
    open_refs: set[str] | None,
) -> bool:
    if resolved_refs is not None and not any(ref in resolved_refs for ref in refs):
        return False
    if open_refs is not None:
        return all(ref not in open_refs for ref in refs)
    return all(_ref_matches_fixed(ref, fixed_ids) for ref in refs)


def _step_should_complete(
    step: object,
    fixed_ids: set[str],
    resolved_refs: set[str] | None,
    open_refs: set[str] | None,
) -> bool:
    if not isinstance(step, dict) or step.get("done"):
        return False
    refs = coerce_sequence(step.get("issue_refs"))
    if not refs:
        return False
    return _refs_are_fixed(refs, fixed_ids, resolved_refs, open_refs)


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
            if not _step_should_complete(step, fixed_ids, resolved_refs, open_refs):
                continue
            step["done"] = True
            messages.append(
                f"  Step {i + 1} of '{name}' auto-completed: {step.get('title', '')}"
            )
    return messages


__all__ = [
    "auto_complete_steps",
    "format_steps",
    "normalize_step",
    "parse_steps_file",
    "step_summary",
]
