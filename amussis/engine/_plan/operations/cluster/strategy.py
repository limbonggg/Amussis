"""Pure grouping/description/action strategy for plan auto-clustering."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.registry import DetectorMeta
from amussis.engine._plan.schema.constants import AUTO_PREFIX
from amussis.engine.contracts.issues import (
    is_review_defect_work_item,
    is_assessment_request,
)


def _detail_kind(detail) -> str:
    """Clustering subtype from ``detail.kind``, namespace-free.

    Clippy findings carry the bare lint name as ``kind`` (and the full
    ``clippy::<lint>`` code as ``code``); strip a ``clippy::`` prefix
    here too so a full code pasted into ``kind`` still clusters per
    lint instead of yielding a four-part grouping key whose subtype
    slot reads ``clippy``.
    """
    kind = str(detail.get("kind") or "").strip()
    if kind.startswith("clippy::"):
        kind = kind[len("clippy::"):]
    return kind


def _review_grouping_key(issue: dict, detector: str) -> str:
    detail = coerce_mapping(issue.get("detail"))
    dimension = detail.get("dimension", "")
    if dimension:
        return f"review::{dimension}"
    return f"detector::{detector}"


def _detector_kind_key(prefix: str, detector: str, kind: str) -> str:
    if kind:
        return f"{prefix}::{detector}::{kind}"
    return f"{prefix}::{detector}"


def grouping_key(issue: dict, meta: DetectorMeta | None) -> str | None:
    """Compute a deterministic grouping key for a issue.

    Returns ``None`` for judgment-required detectors — these flow through the
    review process as mechanical evidence rather than becoming auto-tasks.
    """
    detector = issue.get("detector", "")

    if meta is None:
        return f"detector::{detector}"

    if is_review_defect_work_item(issue) or is_assessment_request(issue):
        return _review_grouping_key(issue, detector)

    if meta.needs_judgment:
        return None

    kind = _detail_kind(coerce_mapping(issue.get("detail")))
    if meta.action_type == "auto_fix":
        return _detector_kind_key("auto", detector, kind)
    return _detector_kind_key("detector", detector, kind)


def cluster_name_from_key(key: str) -> str:
    """Convert a grouping key to an ``auto/...`` cluster name."""
    parts = key.split("::")
    if len(parts) == 2:
        prefix_type = parts[0]
        if prefix_type == "review":
            return f"{AUTO_PREFIX}review-{parts[1]}"
        return f"{AUTO_PREFIX}{parts[1]}"
    if len(parts) == 3:
        return f"{AUTO_PREFIX}{parts[1]}-{parts[2]}"
    return f"{AUTO_PREFIX}{key.replace('::', '-')}"


def _review_description(count: int, detector: str, members: list[dict]) -> str:
    detail = coerce_mapping(members[0].get("detail")) if members else {}
    dimension = detail.get("dimension", detector)
    return f"Address {count} {dimension} review issues"


def _description_subject(
    members: list[dict], meta: DetectorMeta | None, detector: str
) -> str:
    display = meta.display if meta else detector
    kind = (
        _detail_kind(coerce_mapping(members[0].get("detail"))) if members else ""
    )
    if kind:
        return f"{display} ({kind})"
    return display


def generate_description(
    members: list[dict],
    meta: DetectorMeta | None,
) -> str:
    """Generate a human-readable cluster description."""
    count = len(members)
    detector = members[0].get("detector", "") if members else ""

    if is_review_defect_work_item(members[0]) or is_assessment_request(members[0]):
        return _review_description(count, detector, members)

    subject = _description_subject(members, meta, detector)

    if meta and meta.action_type == "auto_fix":
        return f"Remove {count} {subject} issues"

    return f"Fix {count} {subject} issues"


def subtype_has_fixer(meta: DetectorMeta, subtype: str | None) -> str | None:
    """Check if a subtype maps to a detector fixer."""
    if not meta.fixers or not subtype:
        return None
    fixer_name = subtype.replace("_", "-")
    if fixer_name in meta.fixers:
        return fixer_name
    for fixer in meta.fixers:
        if subtype in fixer:
            return fixer
    return None


def strip_guidance_examples(guidance: str) -> str:
    """Strip subtype examples from guidance text."""
    if " — " in guidance:
        return guidance.split(" — ", 1)[0].strip()
    return guidance


_ACTION_TYPE_TEMPLATES: dict[str, str] = {
    "reorganize": "reorganize with amussis move",
    "refactor": "review and refactor each issue",
    "manual_fix": "review and fix each issue",
}


def _fixer_action(meta: DetectorMeta, subtype: str | None) -> str | None:
    if subtype and meta.fixers:
        matched_fixer = subtype_has_fixer(meta, subtype)
        if matched_fixer:
            return f"amussis autofix {matched_fixer} --dry-run"
    elif meta.action_type == "auto_fix" and meta.fixers:
        return f"amussis autofix {meta.fixers[0]} --dry-run"
    return None


def generate_action(
    meta: DetectorMeta | None,
    subtype: str | None,
) -> str:
    """Generate an action string from detector metadata."""
    if meta is None:
        return "review and fix each issue"

    fixer_action = _fixer_action(meta, subtype)
    if fixer_action is not None:
        return fixer_action

    if meta.tool == "move":
        return "amussis move"

    if meta.guidance:
        if subtype:
            return strip_guidance_examples(meta.guidance)
        return meta.guidance

    return _ACTION_TYPE_TEMPLATES.get(meta.action_type, "review and fix each issue")


__all__ = [
    "cluster_name_from_key",
    "generate_action",
    "generate_description",
    "grouping_key",
    "strip_guidance_examples",
]
