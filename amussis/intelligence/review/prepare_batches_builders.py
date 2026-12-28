"""Top-level batch building APIs for holistic review preparation."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from .personas import persona_for_dimension
from .prepare_batches_builders_helpers import (
    _batch_selected_dimensions,
    _concern_evidence,
    _concern_source_issues,
    _concern_types,
    _detector_from_source_id,
    _dimension_batch,
    _evidence_target_dimension,
    _prioritize_protected,
    _protected_set,
    _valid_dimensions,
)
from .prepare_batches_collectors import _DIMENSION_FILE_MAPPING, _FILE_COLLECTORS
from .prepare_batches_core import (
    _ensure_holistic_context,
    _normalize_file_path,
)
from .prepare_batches_ranking import rank_evidence_for_dimension

if TYPE_CHECKING:
    from amussis.intelligence.review._context.models import HolisticContext
    from amussis.state_io import StateModel

EVIDENCE_FILES_CAP: int = 100
# Per-dimension quota below the family cap, pool-scaled: emit at most
# ``min(EVIDENCE_DIMENSION_QUOTA, ceil(pool / 2))`` files (see
# ``_dimension_quota``). Fixed quotas were simulated on the frozen baseline
# protocol (pytest fixture, 81 files, pools 54/37/27/24/17/14/12/6): a fixed
# 28 leaves four same-family groups set-identical (small pools never bind)
# and squeaks max cross-family Jaccard under the baseline by 0.003, while
# halving every pool discriminates at every scale — no identical groups,
# max cross-family Jaccard 0.375 vs baseline 0.455, median 0.107 vs 0.224
# (shipped measurement, report `local/reports/d2-completion.md`).
# Half-pool also answers the Django-scale shape: the ranker still sees the
# full uncapped pool, and the 25 ceiling keeps large-pool emission bounded
# well under the 100 cap.
EVIDENCE_DIMENSION_QUOTA: int = 25


def _dimension_quota(pool_size: int, cap: int) -> int:
    """Files to emit for one dimension from a pool of *pool_size*.

    Half the pool (rounded up), floored at 3 so tiny pools keep a readable
    list, capped by both the dimension quota and the family cap. A
    non-positive cap emits nothing.
    """
    if pool_size <= 0 or cap <= 0:
        return 0
    half = (pool_size + 1) // 2
    quota = min(EVIDENCE_DIMENSION_QUOTA, max(3, half))
    return min(quota, cap)


_EVIDENCE_ERROR_MAX_CHARS = 200


def _relevant_detectors_for_dimensions(dimensions: list[str]) -> set[str]:
    from amussis.base.registry import dimension_to_detectors

    dim_detectors = dimension_to_detectors()
    relevant: set[str] = set()
    for dim in dimensions:
        relevant.update(dim_detectors.get(dim, ()))
    return relevant


def _open_finding_detector(issue: object) -> str | None:
    if not isinstance(issue, dict):
        return None
    status = str(issue.get("status", "")).strip()
    if status not in ("open", "reopened"):
        return None
    return str(issue.get("detector", "")).strip()


def _tally_findings_by_detector(
    issues: dict, relevant: set[str]
) -> tuple[dict[str, int], dict[str, int]]:
    from amussis.base.registry import JUDGMENT_DETECTORS

    judgment: dict[str, int] = {}
    mechanical: dict[str, int] = {}
    for issue in issues.values():
        detector = _open_finding_detector(issue)
        if detector is None or detector not in relevant:
            continue
        target = judgment if detector in JUDGMENT_DETECTORS else mechanical
        target[detector] = target.get(detector, 0) + 1
    return judgment, mechanical


def _count_findings_for_dimensions(
    state: StateModel,
    dimensions: list[str],
) -> tuple[dict[str, int], dict[str, int]]:
    """Count open findings for detectors relevant to the given dimensions.

    Returns (judgment_counts, mechanical_counts) keyed by detector name.
    """
    relevant = _relevant_detectors_for_dimensions(dimensions)
    if not relevant:
        return {}, {}

    issues: object = state.get("work_items")
    if not isinstance(issues, dict):
        return {}, {}

    return _tally_findings_by_detector(issues, relevant)


def _detector_to_dimensions() -> dict[str, set[str]]:
    from amussis.base.registry import dimension_to_detectors

    detector_dimensions: dict[str, set[str]] = {}
    for dimension, detectors in dimension_to_detectors().items():
        for detector in detectors:
            detector_dimensions.setdefault(detector, set()).add(dimension)
    return detector_dimensions


def _protected_issue_files(
    issue: object, detector_dimensions: dict[str, set[str]]
) -> tuple[set[str], str] | None:
    if not isinstance(issue, dict):
        return None
    from amussis.base.enums import Status, canonical_issue_status

    if canonical_issue_status(issue.get("status")) != Status.OPEN:
        return None
    if issue.get("suppressed"):
        return None
    dimensions = detector_dimensions.get(str(issue.get("detector", "")).strip())
    if not dimensions:
        return None
    raw_file = issue.get("file", "")
    if not isinstance(raw_file, str):
        return None
    normalized = _normalize_file_path(raw_file.replace("\\", "/"))
    if normalized is None:
        return None
    return dimensions, normalized


def protected_files_by_dimension(
    state: StateModel | None,
) -> dict[str, set[str]]:
    """Map each subjective dimension to the files it already flags open.

    The inverse of ``dimension_to_detectors`` (detector -> subjective
    dimensions, from ``DetectorMeta.subjective_dimensions``), keyed in the
    batch dimension keyspace (``type_safety``, ``contract_coherence``…)
    so ``attach_evidence_manifest`` can match it against
    ``batch["dimensions"][0]``. The mechanical-scoring keyspace
    (``get_dimension_for_detector(...).name`` — ``Code quality``,
    ``Security``…) never intersects the batch keys, so it cannot drive
    protection; dimensions with no detector mapping honestly get no set.

    Only canonical-open, non-suppressed items protect — the queue's own
    filter (``canonical_issue_status(...) == Status.OPEN and not
    suppressed``): a reopened item persists as ``open``, and a suppressed
    row is silenced even while open, so neither a legacy ``reopened``
    token nor a suppressed row earns its file protection. Files pass the
    same normalization and spelling the collector pool uses
    (``_normalize_file_path`` over the posix spelling), so a protected
    file matches its pool entry exactly when the collector emitted it.
    """
    if state is None:
        return {}
    detector_dimensions = _detector_to_dimensions()
    if not detector_dimensions:
        return {}

    issues: object = state.get("work_items")
    if not isinstance(issues, dict):
        return {}

    protected: dict[str, set[str]] = {}
    for issue in issues.values():
        matched = _protected_issue_files(issue, detector_dimensions)
        if matched is None:
            continue
        dimensions, normalized = matched
        for dimension in dimensions:
            protected.setdefault(dimension, set()).add(normalized)
    return protected


def build_investigation_batches(
    holistic_ctx,
    lang: object,
    *,
    repo_root: Path | None = None,
    max_files_per_batch: int | None = None,
    state: StateModel | None = None,
) -> list[dict]:
    """Build one batch per dimension from holistic context."""
    _ensure_holistic_context(holistic_ctx)
    del lang
    del repo_root
    del max_files_per_batch

    batches: list[dict] = []

    for dimension in _DIMENSION_FILE_MAPPING:
        batch: dict[str, object] = {
            "name": dimension,
            "dimensions": [dimension],
            "why": f"{dimension} review",
        }

        if state is not None:
            j_counts, m_counts = _count_findings_for_dimensions(state, [dimension])
            if j_counts:
                batch["judgment_finding_counts"] = j_counts
            if m_counts:
                batch["mechanical_finding_counts"] = m_counts

        batches.append(batch)

    # Persona by dimension family, not round-robin order.
    for batch in batches:
        raw_dims = batch.get("dimensions")
        if isinstance(raw_dims, list) and raw_dims:
            primary = str(raw_dims[0])
        else:
            primary = str(batch.get("name", "") or "")
        batch["persona"] = persona_for_dimension(primary).name

    return batches


def filter_batches_to_dimensions(
    batches: list[dict],
    dimensions: list[str],
    *,
    fallback_max_files: int | None = 80,
) -> list[dict]:
    """Keep only batches whose dimension is in the active set."""
    del fallback_max_files
    selected = _valid_dimensions(dimensions)
    if not selected:
        return []
    selected_set = set(selected)
    filtered: list[dict] = []
    covered: set[str] = set()
    for batch in batches:
        batch_dims = _batch_selected_dimensions(batch, selected_set)
        if not batch_dims:
            continue
        filtered.append({**batch, "dimensions": batch_dims})
        covered.update(batch_dims)

    missing = [dim for dim in selected if dim not in covered]
    for dim in missing:
        filtered.append(_dimension_batch(dim))
    return filtered


def _collect_evidence_files(
    family: str, ctx: Any
) -> tuple[Any, str | None]:
    try:
        collector = _FILE_COLLECTORS[family]
        return collector(ctx, max_files=None), None
    except Exception as exc:  # noqa: BLE001 - prepare must not crash on evidence
        message = f"{type(exc).__name__}: {exc}"
        return None, message[:_EVIDENCE_ERROR_MAX_CHARS]


def _record_evidence_files(
    batch: dict,
    files: Any,
    ranked: list,
    cap: int,
) -> None:
    quota = _dimension_quota(len(ranked), cap)
    emitted = ranked[:quota] if len(ranked) > quota else ranked
    batch["evidence_files"] = emitted
    dropped = len(files) - len(emitted)
    if dropped > 0:
        batch["evidence_files_truncated"] = dropped


def attach_evidence_manifest(
    batches: list[dict],
    holistic_ctx: HolisticContext | dict,
    *,
    cap: int = EVIDENCE_FILES_CAP,
    protected_by_dimension: dict[str, set[str]] | None = None,
) -> None:
    """Attach per-dimension file evidence to investigation batches.

    Runs after dimension filtering, so ``--dimensions`` restricts which
    collectors execute, and before scope filtering, so collector output passes
    through the same scope boundary as the rest of the batch payload.

    Collectors run with ``max_files=None`` and the cap is applied here: a
    collector that truncated first would make ``evidence_files_truncated``
    understate how many files its priority order actually emitted. Truncation
    drops the tail (collectors emit strongest signals first) and is always
    disclosed, mirroring ``concern_signals_dropped``.

    The pool is then reranked per dimension (see
    ``prepare_batches_ranking``) and truncated to the per-dimension quota
    when the pool exceeds it. ``evidence_files_truncated`` measures
    collector-pool-minus-emitted either way: quota drops are disclosed
    exactly like cap drops, so a reviewer never sees a silently shortened
    list.

    ``protected_by_dimension`` (see ``protected_files_by_dimension``)
    guarantees a dimension sees the files it already flags: protected
    files that are in the collector pool are promoted ahead of the quota
    cut, stable in rank order among themselves. Protected files outside
    the pool never enter it — the pool boundary is untouched and absence
    stays honest. When the protected set exceeds the quota, rank order
    decides among the protected and the overflow stays disclosed through
    ``evidence_files_truncated``.

    A dimension absent from the mapping (for example a synthesized custom
    dimension) gets no evidence keys at all: absence is the honest signal, and
    an empty list would falsely claim the collector ran and found nothing.
    Collector failures stamp an empty list plus a bounded error description
    rather than crashing preparation.
    """
    ctx = _ensure_holistic_context(holistic_ctx)
    for batch in batches:
        dimension = _evidence_target_dimension(batch)
        if dimension is None:
            continue
        family = _DIMENSION_FILE_MAPPING.get(dimension)
        if family is None:
            continue
        batch["evidence_collector"] = family
        files, error = _collect_evidence_files(family, ctx)
        if error is not None:
            batch["evidence_files"] = []
            batch["evidence_collector_error"] = error
            continue
        # Rank the full uncapped pool, then apply quota: the cap bounds
        # emission, never the pool the ranker sees, and the disclosure
        # counts every file the collector emitted but this dimension did
        # not receive (cap drops and quota drops alike).
        ranked = rank_evidence_for_dimension(dimension, files, ctx)
        ranked = _prioritize_protected(
            ranked, _protected_set(protected_by_dimension, dimension)
        )
        _record_evidence_files(batch, files, ranked, cap)


def _concern_signal(concern: Any, candidate: str) -> dict[str, object]:
    evidence = _concern_evidence(concern)
    summary = str(getattr(concern, "summary", "")).strip()
    question = str(getattr(concern, "question", "")).strip()
    concern_type = str(getattr(concern, "type", "")).strip()
    fingerprint = str(getattr(concern, "fingerprint", "")).strip()
    source_issues = _concern_source_issues(concern)
    signal: dict[str, object] = {
        "type": concern_type or "design_concern",
        "file": candidate,
        "summary": summary or "Mechanical concern requires subjective judgment",
        "question": question or "Is this pattern intentional or debt?",
        "evidence": evidence,
    }
    if fingerprint:
        signal["fingerprint"] = fingerprint
    if source_issues:
        signal["finding_ids"] = list(source_issues)
    return signal


def _collect_concern_signals(
    concerns: list, limit: int | None
) -> tuple[list[dict[str, object]], int]:
    seen: set[str] = set()
    concern_signals: list[dict[str, object]] = []
    dropped_signals = 0
    file_count = 0
    for concern in concerns:
        candidate = _normalize_file_path(getattr(concern, "file", ""))
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        if limit is not None and file_count >= limit:
            dropped_signals += 1
            continue
        file_count += 1
        concern_signals.append(_concern_signal(concern, candidate))
    return concern_signals, dropped_signals


def _concern_detector_counts(concerns: list) -> dict[str, int]:
    detector_counts: dict[str, int] = {}
    seen_source_ids: set[str] = set()
    for concern in concerns:
        for sid in getattr(concern, "source_issues", ()):
            sid_str = str(sid)
            if sid_str in seen_source_ids:
                continue
            seen_source_ids.add(sid_str)
            detector = _detector_from_source_id(sid_str)
            if detector:
                detector_counts[detector] = detector_counts.get(detector, 0) + 1
    return detector_counts


def batch_concerns(
    concerns: list,
    *,
    max_files: int | None = None,
    active_dimensions: list[str] | None = None,
) -> dict | None:
    """Build investigation batch from mechanical concern signals.

    ``max_files`` bounds the number of distinct files whose signals are carried
    into the prompt.  A cap that would drop signals is never silent: the batch
    records how many were omitted in ``concern_signals_dropped`` so the packet
    can disclose the truncation.
    """
    del active_dimensions
    if not concerns:
        return None

    types = _concern_types(concerns)
    why_parts = ["mechanical detectors identified structural patterns needing judgment"]
    if types:
        why_parts.append(f"concern types: {', '.join(types)}")

    limit = max_files if isinstance(max_files, int) and max_files > 0 else None
    concern_signals, dropped_signals = _collect_concern_signals(concerns, limit)
    detector_counts = _concern_detector_counts(concerns)

    result: dict[str, object] = {
        "name": "design_coherence",
        "dimensions": ["design_coherence"],
        "why": "; ".join(why_parts),
        "concern_signals": concern_signals,
        "concern_signal_count": len(concern_signals),
    }
    if dropped_signals:
        result["concern_signals_dropped"] = dropped_signals
        result["why"] = (
            f"{result['why']}; {dropped_signals} concern signal(s) omitted "
            f"by the {limit}-file cap"
        )
    if detector_counts:
        result["judgment_finding_counts"] = detector_counts
    return result


__all__ = [
    "EVIDENCE_DIMENSION_QUOTA",
    "EVIDENCE_FILES_CAP",
    "attach_evidence_manifest",
    "batch_concerns",
    "build_investigation_batches",
    "filter_batches_to_dimensions",
]
