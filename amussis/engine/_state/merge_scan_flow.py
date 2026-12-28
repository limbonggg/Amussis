"""Flow stages extracted from ``merge_scan``.

``amussis.engine._state.merge`` keeps the public ``merge_scan`` door and the
callables it resolves at call time (``utc_now``, ``recompute_stats``,
``compute_score_attribution``). This module owns the cohesive stages that
prepare scan inputs, upsert current findings, derive detector coverage, apply
dispositions, and finalize the merge diff. Each stage preserves the merge
order and returns plain values so the facade keeps its lookup seams.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from amussis.base.enums import Status
from amussis.base.registry import DETECTORS
from amussis.engine._state.merge_history import (
    _build_merge_diff,
    _compute_suppression,
    _merge_scan_inputs,
    _record_scan_metadata,
)
from amussis.engine._state.merge_issues import (
    apply_semantic_corrections,
    find_suspect_detectors,
    upsert_issues,
    verify_disappeared,
)
from amussis.engine._state.merge_options import MergeScanOptions
from amussis.engine._state.schema import validate_state_invariants
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.contracts.state_reads import lang_scan_metadata
from amussis.engine.contracts.state_types import ScanDiff, StateModel

@dataclass(frozen=True)
class UpsertedScan:
    """Result of upserting one scan's current findings into persisted state."""

    existing: dict[str, Any]
    ignore_patterns: list[str]
    current_ids: set[str]
    new_count: int
    reopened_count: int
    current_by_detector: dict[str, int]
    ignored_count: int
    upsert_changed: set[str]
    raw_issues: int
    suppressed_pct: float


@dataclass(frozen=True)
class DetectorCoverage:
    """Detector confirmation and suspect sets derived for this merge."""

    confirmed: set[str]
    deregistered: set[str]
    suspect: set[str]
    diff_suspect: set[str]


@dataclass(frozen=True)
class DispositionOutcome:
    """Counts and changed detector ids produced by issue disposition."""

    auto_resolved: int
    skipped_other_lang: int
    resolved_out_of_scope: int
    resolve_changed: set[str]


def prepare_merge_inputs(
    state: StateModel,
    options: MergeScanOptions,
    *,
    now: str,
) -> None:
    """Record scan metadata and merge potentials/metrics in scan order."""
    # Confirmed-vs-ineligible is decided from this scan's options before any
    # record is written: a detector the scan could not confirm (reduced
    # coverage or a crashed phase) may only land scoped evidence, never a
    # complete headline, and its previous headline stays when it published
    # nothing (see ``_merge_scan_inputs``). The disposition machinery below
    # recomputes its own confirmed set from the merged inventory; this set
    # gates only the potential records.
    record_ineligible = frozenset(options.unconfirmed_detectors) | frozenset(
        options.unexecuted_detectors
    )
    if options.record_scan:
        _record_scan_metadata(
            state,
            now,
            lang=options.lang,
            include_slow=options.include_slow,
            scan_path=options.scan_path,
            deferred=options.deferred,
            scan_profile=options.scan_profile,
            declared_detectors=options.declared_detectors,
        )
    new_scope = options.scan_path
    is_file_scoped = options.scoped_files is not None
    is_partial_scan = is_file_scoped or (
        isinstance(new_scope, str) and new_scope not in ("", ".")
    )
    scope: str | None
    if is_file_scoped:
        scope = options.partial_scope_label or "changed-since"
    elif is_partial_scan:
        scope = new_scope
    else:
        scope = "project"
    _merge_scan_inputs(
        state,
        lang=options.lang,
        potentials=options.potentials,
        merge_potentials=options.merge_potentials,
        codebase_metrics=options.codebase_metrics,
        partial_scan=is_partial_scan,
        ineligible_detectors=record_ineligible,
        scan_time=now,
        scope=scope,
    )


def upsert_scan_issues(
    state: StateModel,
    current_issues: list[dict],
    options: MergeScanOptions,
    *,
    now: str,
) -> UpsertedScan:
    """Upsert current findings and compute suppression metadata."""
    existing: dict[str, Any] = state["work_items"]
    ignore_patterns = list(options.ignore or [])
    ignore_metadata = dict(options.ignore_metadata or {})
    (
        current_ids,
        new_count,
        reopened_count,
        current_by_detector,
        ignored_count,
        upsert_changed,
    ) = upsert_issues(
        existing,
        current_issues,
        ignore_patterns,
        now,
        lang=options.lang,
        ignore_metadata=ignore_metadata,
        canonical_false_positive_ids=options.canonical_false_positive_ids,
    )
    raw_issues = len(current_issues)
    return UpsertedScan(
        existing=existing,
        ignore_patterns=ignore_patterns,
        current_ids=current_ids,
        new_count=new_count,
        reopened_count=reopened_count,
        current_by_detector=current_by_detector,
        ignored_count=ignored_count,
        upsert_changed=upsert_changed,
        raw_issues=raw_issues,
        suppressed_pct=_compute_suppression(raw_issues, ignored_count),
    )


def _declared_detectors_for_carryover(
    state: StateModel,
    options: MergeScanOptions,
) -> frozenset[str] | None:
    declared = options.declared_detectors
    if declared is not None:
        return declared
    recorded = lang_scan_metadata(state, options.lang).get("declared_detectors")
    if not isinstance(recorded, (list, tuple, set, frozenset)):
        return None
    return (
        frozenset(
            item for item in recorded if isinstance(item, str) and item.strip()
        )
        or None
    )


def _carry_over_clean_zero_detectors(
    state: StateModel,
    options: MergeScanOptions,
    *,
    lang: str,
    previous_potentials: dict[str, Any],
    unconfirmed_detectors: frozenset[str],
    ran_detectors: set[str],
) -> None:
    declared = _declared_detectors_for_carryover(state, options)
    if declared is None:
        return
    unexecuted = frozenset(options.unexecuted_detectors)
    for detector in previous_potentials.get(lang, {}):
        if detector in unconfirmed_detectors or detector in unexecuted:
            continue
        if is_scoring_excluded_detector(detector):
            continue
        if detector not in DETECTORS:
            continue
        if detector not in declared:
            continue
        ran_detectors.add(detector)


def _find_deregistered_detectors(existing: dict[str, Any]) -> set[str]:
    deregistered: set[str] = set()
    for issue in existing.values():
        if not isinstance(issue, dict):
            continue
        detector = str(issue.get("detector") or "").strip()
        if detector and detector != "unknown" and detector not in DETECTORS:
            deregistered.add(detector)
    return deregistered


def _ran_detectors(
    options: MergeScanOptions, unconfirmed_detectors: frozenset[str]
) -> set[str] | None:
    if options.potentials is None:
        return None
    return set(options.potentials.keys()) - unconfirmed_detectors


def _clean_zero_carryover_lang(options: MergeScanOptions) -> str | None:
    if options.include_slow and not options.import_merge:
        return options.lang
    return None


def derive_detector_coverage(
    state: StateModel,
    options: MergeScanOptions,
    *,
    existing: dict[str, Any],
    current_by_detector: dict[str, int],
    previous_potentials: dict[str, Any],
) -> DetectorCoverage:
    """Derive confirmed, deregistered, and suspect detector sets."""
    unconfirmed_detectors = frozenset(options.unconfirmed_detectors)
    ran_detectors = _ran_detectors(options, unconfirmed_detectors)
    confirmed_detectors = set(current_by_detector) - unconfirmed_detectors
    if ran_detectors is not None:
        confirmed_detectors.update(ran_detectors)
        lang = _clean_zero_carryover_lang(options)
        if lang:
            # Clean-zero runs: some phases publish no potentials entry when they
            # find nothing, so a successful zero is indistinguishable from
            # "never ran" in this scan's inventory alone. The previous scan's
            # inventory for this language is the phase-set evidence: with slow
            # phases included, a detector that ran last scan and has no reduced
            # coverage this scan ran clean. Genuine failures record reduced
            # coverage (``unconfirmed_detectors``) and stay suspect.
            #
            # Carryover is evidence-bounded: it only confirms ids still registered
            # globally (``DetectorMeta`` has no lang, so the registry cannot prove
            # this language's phase set — ids deregistered everywhere drop here),
            # only ids in the declared phase set, and never ids a crashed phase
            # left unexecuted (``unexecuted_detectors``, by real id). The scan
            # workflow supplies both sets from its selected phases, so the label
            # fallback (a crashed phase recorded under its label) cannot confirm:
            # undeclared ids intersect out, declared-but-crashed ids are
            # unexecuted. A caller that omits the set falls back to the last
            # boundary scan's recorded phase set; with no recorded set there is no
            # carryover at all (a clean zero cannot be told from a crashed phase).
            _carry_over_clean_zero_detectors(
                state,
                options,
                lang=lang,
                previous_potentials=previous_potentials,
                unconfirmed_detectors=unconfirmed_detectors,
                ran_detectors=ran_detectors,
            )
            confirmed_detectors.update(ran_detectors)
    deregistered_detectors: set[str] = set()
    if options.potentials is not None and not options.import_merge:
        deregistered_detectors = _find_deregistered_detectors(existing)
    if deregistered_detectors:
        confirmed_detectors.update(deregistered_detectors)
    transient_suspect_detectors = find_suspect_detectors(
        existing,
        current_by_detector,
        options.force_resolve,
        ran_detectors,
    ) - deregistered_detectors
    return DetectorCoverage(
        confirmed=confirmed_detectors,
        deregistered=deregistered_detectors,
        suspect=transient_suspect_detectors | unconfirmed_detectors,
        diff_suspect=transient_suspect_detectors - unconfirmed_detectors,
    )


def _is_deregistered_resolved_issue(
    issue: dict[str, Any], deregistered: set[str] | frozenset[str]
) -> bool:
    return (
        issue.get("status") == Status.AUTO_RESOLVED
        and issue.get("resolution_kind") == "scan_absent"
        and str(issue.get("detector") or "").strip() in deregistered
    )


def apply_scan_dispositions(
    options: MergeScanOptions,
    coverage: DetectorCoverage,
    *,
    existing: dict[str, Any],
    current_ids: set[str],
    now: str,
) -> DispositionOutcome:
    """Apply corrections, verify disappearances, and note deregistered fixes."""
    semantic_correction_ids = apply_semantic_corrections(
        existing,
        current_ids,
        options.semantic_corrections,
        now,
        lang=options.lang,
        scan_path=options.scan_path,
        confirmed_detectors=coverage.confirmed,
        suspect_detectors=coverage.suspect,
    )
    (
        auto_resolved,
        skipped_other_lang,
        resolved_out_of_scope,
        resolve_changed,
    ) = verify_disappeared(
        existing,
        current_ids,
        coverage.diff_suspect,
        now,
        lang=options.lang,
        scan_path=options.scan_path,
        exclude=options.exclude,
        attested_excludes=options.attested_excludes,
        project_root=options.project_root,
        zone_map=options.zone_map,
        confirmed_detectors=coverage.confirmed,
        semantic_correction_ids=semantic_correction_ids,
        import_merge=options.import_merge,
        scoped_files=options.scoped_files,
    )
    if coverage.deregistered:
        for issue in existing.values():
            if isinstance(issue, dict) and _is_deregistered_resolved_issue(
                issue, coverage.deregistered
            ):
                issue["note"] = (
                    "Auto-resolved: detector "
                    f"{issue.get('detector')} is no longer registered"
                )
    return DispositionOutcome(
        auto_resolved=auto_resolved,
        skipped_other_lang=skipped_other_lang,
        resolved_out_of_scope=resolved_out_of_scope,
        resolve_changed=resolve_changed,
    )


def finalize_merge_scan(
    state: StateModel,
    *,
    existing: dict[str, Any],
    current_ids: set[str],
    new_count: int,
    reopened_count: int,
    auto_resolved: int,
    suspect_detectors: set[str],
    skipped_other_lang: int,
    resolved_out_of_scope: int,
    ignored_count: int,
    ignore_pattern_count: int,
    raw_issues: int,
    suppressed_pct: float,
) -> ScanDiff:
    """Validate invariants and build the merge diff summary."""
    chronic_reopeners = [
        issue
        for issue in existing.values()
        if issue.get("reopen_count", 0) >= 2 and issue["status"] == Status.OPEN
    ]

    validate_state_invariants(state)
    return _build_merge_diff(
        new_count=new_count,
        auto_resolved=auto_resolved,
        reopened_count=reopened_count,
        current_ids=current_ids,
        suspect_detectors=suspect_detectors,
        chronic_reopeners=chronic_reopeners,
        skipped_other_lang=skipped_other_lang,
        resolved_out_of_scope=resolved_out_of_scope,
        ignored_count=ignored_count,
        ignore_pattern_count=ignore_pattern_count,
        raw_issues=raw_issues,
        suppressed_pct=suppressed_pct,
    )
