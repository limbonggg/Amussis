"""Work-item contract and the canonical issue factory.

This is the L1 owner of the tracked-work data shape and its semantic helpers.
Language plugins and engine internals alike construct findings here instead of
reaching into private state modules.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping, NotRequired, TypeAlias, TypedDict, cast

from amussis.base.coercions import coerce_mapping
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.enums import Confidence, Status


class WorkItem(TypedDict):
    """The central data structure: a normalized tracked work item.

    Required keys are seeded by construction: ``make_issue`` writes all
    but the ``NotRequired`` keys below, and the state normalizer
    (``_state/schema.py::_normalize_work_item``) seeds the suppressed trio
    on load, so a normalized item always carries every required key.
    The ``NotRequired`` keys are lifecycle stamps written only by their
    owning doors (``resolution_kind``/``resolution_attestation`` by
    resolution/merge, ``last_reopened_at`` by reopen, ``lang``/``zone``
    by scan merge); absence is meaningful and readers use ``.get``.
    This agrees with ``validate_work_item``: it requires a subset
    (``id``/kind/``origin``/``status``/``tier``/``detector``/``file``/
    ``reopen_count``, plus conditionally-typed ``note``/
    ``last_reopened_at``) and never requires the ``NotRequired`` keys —
    every required key above is either validated or seeded by the
    normalizer before validation runs on the load path.
    """

    id: str
    detector: str
    work_item_kind: str
    issue_kind: str
    origin: str
    file: str
    tier: int
    confidence: Confidence
    summary: str
    detail: dict[str, Any]
    status: Status
    note: str | None
    first_seen: str
    last_seen: str
    resolved_at: str | None
    resolution_kind: NotRequired[str | None]
    reopen_count: int
    last_reopened_at: NotRequired[str | None]
    suppressed: NotRequired[bool]
    suppressed_at: NotRequired[str | None]
    suppression_pattern: NotRequired[str | None]
    resolution_attestation: NotRequired[dict[str, str | bool | None]]
    lang: NotRequired[str]
    zone: NotRequired[str]
    # Scan-owned measurement metadata: true only when the finding is visible
    # outside the detector population it would otherwise be charged against.
    scoring_excluded: NotRequired[bool]


Issue = WorkItem


def utc_now() -> str:
    """Return current UTC timestamp with second-level precision."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def _coerce_confidence(confidence: str) -> Confidence:
    """Return the enum member for a known token; pass custom strings through.

    Language plugins may invent their own confidence tokens, so an unknown
    value must not crash issue creation -- it crosses unchanged and simply
    is not a :class:`Confidence` member.
    """
    try:
        return Confidence(confidence)
    except ValueError:
        return cast(Confidence, confidence)


def make_issue(
    detector: str,
    file: str,
    name: str,
    *,
    tier: int,
    confidence: str,
    summary: str,
    detail: dict | None = None,
) -> Issue:
    """Create a normalized issue dict with a stable ID.

    ``file`` is a discovery key: it is either already relative to the project
    root (``"a.js"``) or absolute. It is normalized with
    :func:`~amussis.base.discovery.file_paths.rel_to_project`, so the stored
    ``file`` — and therefore the issue ID — is the same no matter which
    directory the process was started from. Anchoring at the CWD here would
    turn ``"a.js"`` into ``"../a.js"`` for every scan whose project root is not
    the CWD.
    """
    rfile = rel_to_project(file)
    issue_id = f"{detector}::{rfile}::{name}" if name else f"{detector}::{rfile}"
    now = utc_now()
    # Built as a plain dict (not an ``Issue`` literal): the three semantic
    # keys are written by ``ensure_work_item_semantics`` below, which is
    # also the reason the dict must stay ``dict[str, Any]`` at this point.
    issue: dict[str, Any] = {
        "id": issue_id,
        "detector": detector,
        "file": rfile,
        "tier": tier,
        "confidence": _coerce_confidence(confidence),
        "summary": summary,
        "detail": detail or {},
        "status": Status.OPEN,
        "note": None,
        "first_seen": now,
        "last_seen": now,
        "resolved_at": None,
        "reopen_count": 0,
    }
    ensure_work_item_semantics(issue)
    return cast(Issue, issue)


WorkItemKind: TypeAlias = str
WorkItemOrigin: TypeAlias = str

MECHANICAL_DEFECT = "mechanical_defect"
REVIEW_DEFECT = "review_defect"
REVIEW_CONCERN = "review_concern"
ASSESSMENT_REQUEST = "assessment_request"

SCAN_ORIGIN = "scan"
REVIEW_IMPORT_ORIGIN = "review_import"
SYNTHETIC_TASK_ORIGIN = "synthetic_task"

WORK_ITEM_KINDS: frozenset[str] = frozenset(
    {
        MECHANICAL_DEFECT,
        REVIEW_DEFECT,
        REVIEW_CONCERN,
        ASSESSMENT_REQUEST,
    }
)
WORK_ITEM_ORIGINS: frozenset[str] = frozenset(
    {
        SCAN_ORIGIN,
        REVIEW_IMPORT_ORIGIN,
        SYNTHETIC_TASK_ORIGIN,
    }
)

_LEGACY_KIND_ALIASES: dict[str, str] = {
    "mechanical_finding": MECHANICAL_DEFECT,
    "review_finding": REVIEW_DEFECT,
    "concern_finding": REVIEW_CONCERN,
    "review_request": ASSESSMENT_REQUEST,
}
_LEGACY_ORIGIN_ALIASES: dict[str, str] = {
    "synthetic_request": SYNTHETIC_TASK_ORIGIN,
}

SCORING_EXCLUDED_DETECTORS: frozenset[str] = frozenset(
    {
        "concerns",
        "review",
        "subjective_review",
        "uncalled_functions",
        "unused_enums",
        "signature",
        "stale_wontfix",
        # Zero-weight backlog: forced clippy groups stay visible in
        # show/backlog with per-lint clustering but never enter a score pool.
        "clippy_pedantic",
    }
)


def infer_work_item_kind(
    detector: object,
    *,
    detail: Mapping[str, Any] | None = None,
) -> WorkItemKind:
    """Infer a persisted work-item kind from detector/detail fields."""
    detector_name = str(detector or "").strip()
    detail_dict = detail if isinstance(detail, Mapping) else {}

    if detector_name == "review":
        return REVIEW_DEFECT
    if detector_name == "concerns":
        return REVIEW_CONCERN
    if detector_name in {"subjective_review", "subjective_assessment", "holistic_review"}:
        return ASSESSMENT_REQUEST
    if str(detail_dict.get("concern_verdict", "")).strip().lower() == "confirmed":
        return REVIEW_CONCERN
    return MECHANICAL_DEFECT


def infer_work_item_origin(
    detector: object,
    *,
    detail: Mapping[str, Any] | None = None,
) -> WorkItemOrigin:
    """Infer provenance for a persisted work item."""
    detector_name = str(detector or "").strip()
    detail_dict = detail if isinstance(detail, Mapping) else {}

    if detector_name == "review":
        return REVIEW_IMPORT_ORIGIN
    if detector_name == "concerns":
        verdict = str(detail_dict.get("concern_verdict", "")).strip().lower()
        return REVIEW_IMPORT_ORIGIN if verdict == "confirmed" else SCAN_ORIGIN
    if detector_name in {"subjective_review", "subjective_assessment", "holistic_review"}:
        return SYNTHETIC_TASK_ORIGIN
    return SCAN_ORIGIN


def normalized_work_item_kind(issue: Mapping[str, Any]) -> WorkItemKind:
    """Return the canonical work-item kind, inferring from legacy data when needed."""
    raw_kind = str(
        issue.get("work_item_kind", issue.get("issue_kind", ""))
    ).strip()
    if raw_kind in WORK_ITEM_KINDS:
        return raw_kind
    if raw_kind in _LEGACY_KIND_ALIASES:
        return _LEGACY_KIND_ALIASES[raw_kind]
    return infer_work_item_kind(issue.get("detector", ""), detail=_detail_dict(issue))


def normalized_work_item_origin(issue: Mapping[str, Any]) -> WorkItemOrigin:
    """Return the canonical work-item origin, inferring from legacy data when needed."""
    raw_origin = str(issue.get("origin", "")).strip()
    if raw_origin in WORK_ITEM_ORIGINS:
        return raw_origin
    if raw_origin in _LEGACY_ORIGIN_ALIASES:
        return _LEGACY_ORIGIN_ALIASES[raw_origin]
    return infer_work_item_origin(issue.get("detector", ""), detail=_detail_dict(issue))


def ensure_work_item_semantics(issue: dict[str, Any]) -> None:
    """Populate canonical semantic fields in-place.

    Both ``work_item_kind`` and legacy ``issue_kind`` are written so current
    persisted data and old state files remain readable while canonical runtime
    semantics use the work-item terminology.
    """
    kind = normalized_work_item_kind(issue)
    origin = normalized_work_item_origin(issue)
    issue["work_item_kind"] = kind
    issue["issue_kind"] = kind
    issue["origin"] = origin


def _detail_dict(issue: Mapping[str, Any]) -> Mapping[str, Any]:
    detail = coerce_mapping(issue.get("detail"))
    return detail if isinstance(detail, Mapping) else {}

SYNTHETIC_PREFIXES = ("triage::", "workflow::", "subjective::", "strategy::")


def is_synthetic_id(issue_id: str) -> bool:
    """Return True when a raw plan ID refers to synthetic queue work."""
    return any(issue_id.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)


def is_defect_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) in {
        MECHANICAL_DEFECT,
        REVIEW_DEFECT,
        REVIEW_CONCERN,
    }


def is_objective_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == MECHANICAL_DEFECT


def is_review_defect_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == REVIEW_DEFECT


def is_imported_confirmed_concern(issue: Mapping[str, Any]) -> bool:
    """True for a concern retained from a review import with a confirmed verdict.

    Imported confirmed concerns persist as ``review_concern`` work items with
    ``review_import`` origin. Scan-origin concern signals stay
    ``review_concern`` kind but infer ``scan`` origin (no confirmed verdict),
    so they are excluded here.
    """
    return (
        normalized_work_item_kind(issue) == REVIEW_CONCERN
        and normalized_work_item_origin(issue) == REVIEW_IMPORT_ORIGIN
        and str(_detail_dict(issue).get("concern_verdict", "")).strip().lower()
        == "confirmed"
    )


def is_review_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) in {REVIEW_DEFECT, REVIEW_CONCERN}


def is_assessment_request(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_kind(issue) == ASSESSMENT_REQUEST


def counts_toward_objective_backlog(issue: Mapping[str, Any]) -> bool:
    return is_objective_work_item(issue)


def is_import_only_work_item(issue: Mapping[str, Any]) -> bool:
    return normalized_work_item_origin(issue) == REVIEW_IMPORT_ORIGIN


def is_scoring_excluded_detector(detector: object) -> bool:
    detector_name = str(detector or "").strip()
    return detector_name in SCORING_EXCLUDED_DETECTORS


def is_scoring_excluded_issue(issue: Mapping[str, Any]) -> bool:
    """Whether this individual finding is outside its scoring population."""
    return issue.get("scoring_excluded") is True


def refresh_scan_measurement_context(
    previous: dict[str, Any], current: Mapping[str, Any]
) -> None:
    """Refresh scan-owned zone and scoring measurement metadata on merge."""
    if "zone" in current:
        previous["zone"] = current["zone"]
    if current.get("scoring_excluded") is True:
        previous["scoring_excluded"] = True
    else:
        previous.pop("scoring_excluded", None)


def _occurrence_sort_key(issue: dict[str, Any]) -> tuple[int, int]:
    detail = issue.get("detail")
    if not isinstance(detail, dict):
        return (10**9, 10**9)
    line = detail.get("line")
    col = detail.get("col", detail.get("column"))
    if not isinstance(line, int) or isinstance(line, bool):
        return (10**9, 10**9)
    col_no = col if isinstance(col, int) and not isinstance(col, bool) else 0
    return (line, col_no)


def suffix_occurrences(issues: list[dict]) -> list[dict]:
    """Disambiguate repeated ids within one scan with ``#2``/``#3`` suffixes.

    Ids are position-free (contract §2), so the same defect found twice in
    one file — two identical unused imports, two empty catches — mints the
    same bare id twice. Group by bare id (any existing ``#N`` suffix is
    stripped first, which makes the pass idempotent), sort each group by
    ``(line, col)`` from ``detail``, and suffix every member beyond the
    first. Issues without a usable detail position sort after positioned
    peers, keeping input order among themselves.
    """
    groups: dict[str, list[tuple[int, dict]]] = {}
    for index, issue in enumerate(issues):
        bare = str(issue.get("id", ""))
        head, sep, tail = bare.rpartition("#")
        if sep and tail.isdigit():
            bare = head
        groups.setdefault(bare, []).append((index, issue))
    for bare, members in groups.items():
        if len(members) < 2:
            # A lone pre-suffixed id (e.g. the survivor of a fixed twin,
            # re-run through the pass) normalizes back to the bare id.
            members[0][1]["id"] = bare
            continue
        ordered = sorted(
            members,
            key=lambda pair: (_occurrence_sort_key(pair[1]), pair[0]),
        )
        for position, (_, issue) in enumerate(ordered):
            issue["id"] = bare if position == 0 else f"{bare}#{position + 1}"
    return issues


__all__ = [
    "ASSESSMENT_REQUEST",
    "Issue",
    "MECHANICAL_DEFECT",
    "REVIEW_CONCERN",
    "REVIEW_DEFECT",
    "REVIEW_IMPORT_ORIGIN",
    "SCAN_ORIGIN",
    "SCORING_EXCLUDED_DETECTORS",
    "SYNTHETIC_PREFIXES",
    "SYNTHETIC_TASK_ORIGIN",
    "WORK_ITEM_KINDS",
    "WORK_ITEM_ORIGINS",
    "WorkItem",
    "WorkItemKind",
    "WorkItemOrigin",
    "counts_toward_objective_backlog",
    "ensure_work_item_semantics",
    "infer_work_item_kind",
    "infer_work_item_origin",
    "is_assessment_request",
    "is_defect_work_item",
    "is_imported_confirmed_concern",
    "is_import_only_work_item",
    "is_objective_work_item",
    "is_review_defect_work_item",
    "is_review_work_item",
    "is_scoring_excluded_detector",
    "is_scoring_excluded_issue",
    "is_synthetic_id",
    "make_issue",
    "suffix_occurrences",
    "normalized_work_item_kind",
    "normalized_work_item_origin",
    "refresh_scan_measurement_context",
    "utc_now",
]
