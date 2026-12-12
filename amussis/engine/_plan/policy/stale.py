"""Canonical stale/unscored subjective policy helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_percent, coerce_sequence
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.enums import Status
from amussis.base.text_utils import slugify
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.scorecard.projection import all_subjective_entries


def open_review_ids(state: StateModel | Mapping[str, Any]) -> set[str]:
    """Return IDs of open review/concerns issues from state.

    With the unified pipeline, ``is_defect_work_item`` now includes mechanical
    defects. For staleness/snapshot purposes we still track only review-type
    issues; mechanical findings never make triage stale — they are carried by
    the objective backlog, not by re-running triage.
    """
    from amussis.engine.contracts.issues import is_review_work_item
    return {
        fid
        for fid, f in (work_items_of(state) or coerce_mapping(state.get("issues"))).items()
        if f.get("status") == Status.OPEN and is_review_work_item(f)
    }


def open_review_dimension_ids(
    state: StateModel,
    *,
    subjective_prefix: str = "subjective::",
) -> set[str]:
    """Return ``subjective::<slug>`` IDs whose dimension has an open review finding.

    A dimension covered by open review findings is not a separate review unit:
    the findings are the actionable work, and the queue snapshot suppresses
    dimension items whose ``open_review_issues`` count is nonzero for the same
    reason. Keeping the synthetic placeholder queued would make the plan track
    work no execution surface can serve, so subjective sync excludes these IDs
    from its keep/inject sets until the findings are resolved.
    """
    from amussis.engine.contracts.issues import is_review_work_item

    covered: set[str] = set()
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for issue in issues.values():
        if not isinstance(issue, dict) or issue.get("status") != Status.OPEN:
            continue
        if not is_review_work_item(issue):
            continue
        dimension = coerce_mapping(issue.get("detail")).get("dimension")
        if not isinstance(dimension, str) or not dimension.strip():
            continue
        covered.add(
            _subjective_entry_id(
                dimension.strip().lower(),
                subjective_prefix=subjective_prefix,
            )
        )
    return covered


def triage_open_review_ids(
    plan: PlanModel, state: StateModel | Mapping[str, Any]
) -> set[str]:
    """Return open review IDs that are in automated triage scope.

    Explicitly protected IDs remain open in state.  They are excluded here so
    triage automation cannot re-inject or disposition a user-owned hold.
    """
    return open_review_ids(state) - protected_review_issue_ids(plan)


def issue_exists_in_state(state: StateModel, issue_id: str) -> bool:
    """Return True if the issue exists in state (regardless of status)."""
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    return issues.get(issue_id) is not None

def id_kept_from_other_language(
    state: StateModel,
    issue_id: str,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> bool:
    """Return True when an id the scanned state never heard of must be kept.

    The plan is language-agnostic while state is partitioned per language
    (``state-{lang}.json``), so "absent from this state" does not mean dead:
    the id may be owned by another language's state. ``known_ids`` is the
    union of issue ids across the scanned state and every readable sibling
    state; ``has_unreadable_sibling`` fails closed — an unparseable sibling
    may own any id this state lacks. Ids present in the scanned state are
    never eligible: this state's own document governs them. ``known_ids=None``
    keeps single-state callers on the legacy dead-when-absent rule.
    """
    if known_ids is None or issue_exists_in_state(state, issue_id):
        return False
    return issue_id in known_ids or has_unreadable_sibling

def _subjective_entry_id(
    dimension_key: object,
    *,
    subjective_prefix: str,
) -> str:
    return f"{subjective_prefix}{slugify(str(dimension_key))}"


def _subjective_entries(state: StateModel) -> list[dict]:
    dim_scores = coerce_mapping(state.get("dimension_scores")) or {}
    if not dim_scores:
        return []
    return list(
        all_subjective_entries(cast(dict[str, Any], state), dim_scores=dim_scores)
    )


def _collect_subjective_entry_ids(
    entries: list[dict],
    *,
    subjective_prefix: str,
    predicate,
) -> set[str]:
    collected: set[str] = set()
    for entry in entries:
        dim_key = entry.get("dimension_key", "")
        if not dim_key or not predicate(entry):
            continue
        collected.add(_subjective_entry_id(dim_key, subjective_prefix=subjective_prefix))
    return collected


def current_stale_ids(
    state: StateModel,
    *,
    subjective_prefix: str = "subjective::",
) -> set[str]:
    """Return ``subjective::<slug>`` IDs that are currently stale."""
    return _collect_subjective_entry_ids(
        _subjective_entries(state),
        subjective_prefix=subjective_prefix,
        predicate=lambda entry: bool(entry.get("stale")),
    )


def _assessment_is_placeholder(payload: object) -> bool:
    """Whether a ``subjective_assessments`` payload records no measurement yet.

    Mirrors ``placeholder_assessment`` in
    ``amussis.engine._scoring.subjective.core`` — the predicate that decides
    whether a dimension carries weight in the score — and
    ``_assessed_dimension_keys`` in
    ``amussis.intelligence.review.importing.holistic_cache``, the predicate
    that decides whether an import covers a dimension. A payload the scoring
    layer treats as reset-pending must not be reported as a real measurement
    here, or the plan would never queue its re-review.

    The mirror spell is deliberate (``_plan`` must not import
    ``_scoring.subjective``), so the fourth spelling — a payload whose
    ``score`` cannot be read as a 0-100 number at all — is spelled through
    ``coerce_percent`` here, the same domain rule the canonical predicate
    applies. A corrupt payload carries no verdict: the score gives it zero
    weight as a placeholder, so it must read as unscored here too, or the
    dimension would look measured in the plan while the score counts it as
    unmeasured. A readable ``0`` stays a measurement.
    """
    if not isinstance(payload, dict):
        return False
    return bool(
        payload.get("placeholder") is True
        or payload.get("source") == "scan_reset_subjective"
        or payload.get("reset_by") == "scan_reset_subjective"
        or coerce_percent(payload.get("score")) is None
    )


def _unscored_ids_from_assessments(
    assessments: dict,
    *,
    subjective_prefix: str,
) -> set[str]:
    unscored: set[str] = set()
    for dim_key, payload in assessments.items():
        if not dim_key or not _assessment_is_placeholder(payload):
            continue
        unscored.add(_subjective_entry_id(dim_key, subjective_prefix=subjective_prefix))
    return unscored


def _scored_ids_from_assessments(
    assessments: dict,
    *,
    subjective_prefix: str,
) -> set[str]:
    return {
        _subjective_entry_id(dim_key, subjective_prefix=subjective_prefix)
        for dim_key, payload in assessments.items()
        if dim_key and isinstance(payload, dict) and not _assessment_is_placeholder(payload)
    }


def _unscored_ids_from_dimension_scores(
    entries: list[dict],
    *,
    subjective_prefix: str,
) -> set[str]:
    return _collect_subjective_entry_ids(
        entries,
        subjective_prefix=subjective_prefix,
        predicate=lambda entry: bool(entry.get("placeholder")),
    )


def _scored_ids_from_dimension_scores(
    entries: list[dict],
    *,
    subjective_prefix: str,
) -> set[str]:
    return _collect_subjective_entry_ids(
        entries,
        subjective_prefix=subjective_prefix,
        predicate=lambda entry: not entry.get("placeholder"),
    )


def current_unscored_ids(
    state: StateModel,
    *,
    subjective_prefix: str = "subjective::",
) -> set[str]:
    """Return ``subjective::<slug>`` IDs that are currently unscored.

    Two independent sources can record an unmeasured dimension:

    * ``subjective_assessments[<key>]`` — a review import or a scan reset
      writes one payload per reviewed/reset dimension.
    * ``dimension_scores[*].detectors.subjective_assessment`` — the scan writes
      one entry for *every* default subjective dimension and flags the ones it
      has no assessment for as placeholders.

    Both coexist in a normal state: a scan that assessed a single dimension
    leaves placeholder entries for every never-reviewed dimension in
    ``dimension_scores`` while ``subjective_assessments`` holds only that one
    payload. Neither source may mask the other, so the two are unioned.

    Precedence: an ID is unscored only when at least one source marks it a
    placeholder *and* no source holds a real measurement for it. A real score
    in either source wins, so a stale placeholder flag cannot hide a
    measurement. The result is a set, so a key present in both sources is
    reported once.
    """
    assessments: object = state.get("subjective_assessments")
    if not isinstance(assessments, dict):
        assessments = {}
    entries = _subjective_entries(state)

    unscored = _unscored_ids_from_assessments(
        assessments,
        subjective_prefix=subjective_prefix,
    ) | _unscored_ids_from_dimension_scores(
        entries,
        subjective_prefix=subjective_prefix,
    )
    scored = _scored_ids_from_assessments(
        assessments,
        subjective_prefix=subjective_prefix,
    ) | _scored_ids_from_dimension_scores(
        entries,
        subjective_prefix=subjective_prefix,
    )
    return unscored - scored


def current_under_target_ids(
    state: StateModel,
    *,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
    subjective_prefix: str = "subjective::",
) -> set[str]:
    """Return under-target subjective IDs that are neither stale nor unscored."""
    entries = _subjective_entries(state)
    if not entries:
        return set()

    stale_ids = current_stale_ids(state, subjective_prefix=subjective_prefix)
    unscored_ids = current_unscored_ids(state, subjective_prefix=subjective_prefix)

    def _under_target(entry: dict) -> bool:
        strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
        strict_val = coerce_percent(strict_raw)
        if strict_val is None:
            return False
        return (
            not entry.get("placeholder")
            and not entry.get("stale")
            and strict_val < target_strict
        )

    return {
        item_id
        for item_id in _collect_subjective_entry_ids(
            entries,
            subjective_prefix=subjective_prefix,
            predicate=_under_target,
        )
        if item_id not in stale_ids and item_id not in unscored_ids
    }


def review_issue_snapshot_hash(state: StateModel) -> str:
    """Hash open review/concerns issue IDs to detect triage-relevant changes."""
    review_ids = sorted(open_review_ids(state))
    if not review_ids:
        return ""
    return hashlib.sha256("|".join(review_ids).encode()).hexdigest()[:16]


def triage_review_issue_snapshot_hash(plan: PlanModel, state: StateModel) -> str:
    """Hash only the review IDs that automated triage is allowed to process."""
    review_ids = sorted(triage_open_review_ids(plan, state))
    if not review_ids:
        return ""
    return hashlib.sha256("|".join(review_ids).encode()).hexdigest()[:16]


def compute_new_issue_ids(plan: PlanModel, state: StateModel) -> set[str]:
    """Return open review/concerns IDs that appeared since the last triage."""
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    triaged = set(meta.get("triaged_ids", []))
    active = set(coerce_sequence(meta.get("active_triage_issue_ids")))
    known = triaged | active
    return triage_open_review_ids(plan, state) - known if known else set()


__all__ = [
    "compute_new_issue_ids",
    "current_stale_ids",
    "current_under_target_ids",
    "current_unscored_ids",
    "id_kept_from_other_language",
    "issue_exists_in_state",
    "open_review_dimension_ids",
    "open_review_ids",
    "review_issue_snapshot_hash",
    "triage_open_review_ids",
    "triage_review_issue_snapshot_hash",
]
