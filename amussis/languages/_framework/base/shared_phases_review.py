"""Review-oriented shared detector phases (dupes, security, coverage, etc.)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

from amussis.base.coercions import coerce_percent
from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import make_issue
from amussis.engine.detectors.dupes import detect_duplicates
from amussis.engine.detectors.jscpd_adapter import detect_with_jscpd
from amussis.engine.detectors.security.detector import (
    detect_security_issues as _engine_detect_security_issues,
)
from amussis.engine.detectors.test_coverage.degradation import (
    HookDegradationTracker,
    hook_degradation_tracker,
)
from amussis.engine.detectors.test_coverage.detector import detect_test_coverage
from amussis.engine.contracts.zones import EXCLUDED_ZONES, FileZoneMap, filter_entries
from amussis.languages._framework.base.shared_phases_cache import (
    _boilerplate_cache,
    _detector_cache,
    _detector_tool_key,
    _dupes_cache,
    _file_fingerprint,
    _load_cached_boilerplate_entries,
    _load_cached_security_result,
    _resolve_detector_files,
    _resolve_review_functions,
    _security_cache,
    _security_tool_key,
    _store_cached_boilerplate_entries,
    _store_cached_security_result,
)
from amussis.languages._framework.base.shared_phases_prefetch import (
    _NO_PREFETCH,
    _PREFETCH_BOILERPLATE_KEY,
    _PREFETCH_SECURITY_KEY,
    _consume_detector_inputs,
    _consume_prefetch_result,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorEntry,
    LangRuntimeContract,
    LangSecurityResult,
    SignatureExtractionUnavailable,
)
from amussis.languages._framework.issue_factories import make_dupe_issues
from amussis.state_io import Issue
from .shared_phases_helpers import (
    _entries_to_issues,
    _filter_boilerplate_entries_by_zone,
    _find_external_test_files,
    _log_phase_summary,
    _record_detector_coverage,
)

def _detect_security_issues_default(
    files: list[str],
    zone_map: FileZoneMap | None,
    lang_name: str,
    *,
    scan_root: Path | None = None,
) -> tuple[list[DetectorEntry], int]:
    """Adapt the engine detector's normalized entries to the shared contract.

    ``make_security_entry`` builds every entry with the shared ``DetectorEntry``
    keys; only the engine detector's public annotation is the narrower dict.
    """
    entries, scanned = _engine_detect_security_issues(
        files, zone_map, lang_name, scan_root=scan_root
    )
    return cast(list[DetectorEntry], entries), scanned


# Compatibility export for language phase modules that still import the raw
# security detector symbol from this module.
detect_security_issues = _detect_security_issues_default

def _filter_typed_detector_entries(
    zone_map: FileZoneMap | None,
    entries: list[DetectorEntry],
    detector: str,
) -> list[dict[str, Any]]:
    """Adapt typed detector rows to the legacy zone-filter callable boundary.

    ``DetectorEntry`` instances are mutable dict rows at runtime; the engine
    filter only reads ``file`` and returns the same objects. This cast crosses
    the legacy annotation without copying or mutating detector payloads.
    """
    return filter_entries(zone_map, cast(list[dict[str, Any]], entries), detector)




def _record_dupes_truncation_coverage(
    lang: LangRuntimeContract, truncated_pairs: int
) -> None:
    """Surface cache-cap pair loss as reduced dupes coverage."""
    if truncated_pairs <= 0:
        return
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector="dupes",
            status="reduced",
            confidence=0.95,
            summary=(
                f"Duplicates near-pair cache truncated {truncated_pairs} "
                "pair(s) at the 20,000-pair cap; cold and warm scans can "
                "report different duplicate clusters."
            ),
            impact=(
                "Duplicate-cluster evidence is incomplete: pairs beyond "
                "the cache cap are not replayed on warm rescans."
            ),
            remediation=(
                "Raise the workspace's effective pair volume below the cap "
                "(fewer near-duplicate functions) or accept the reduced "
                "coverage; the cap bounds detector-cache size."
            ),
            tool="dupes",
            reason="near_pair_truncation",
        ),
    )


def phase_dupes(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase runner: detect duplicate functions via lang.extract_functions."""
    functions = _resolve_review_functions(path, lang)

    if lang.zone_map is not None:
        before = len(functions)
        functions = [
            function
            for function in functions
            if lang.zone_map.get(getattr(function, "file", "")) not in EXCLUDED_ZONES
        ]
        excluded = before - len(functions)
        if excluded:
            log(f"         zones: {excluded} functions excluded (non-production)")

    scan_stats: dict[str, object] = {}
    entries, total_functions = detect_duplicates(
        functions,
        cache=_dupes_cache(
            getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
        ),
        scan_stats=scan_stats,
    )
    truncated_value = scan_stats.get("truncated_pairs")
    _record_dupes_truncation_coverage(
        lang, truncated_value if isinstance(truncated_value, int) else 0
    )
    issues = make_dupe_issues(entries, log)
    return issues, {"dupes": total_functions}


def phase_boilerplate_duplication(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase runner: detect repeated boilerplate code via jscpd."""
    cache = _boilerplate_cache(
        getattr(lang, "review_cache", None), str(getattr(lang, "name", ""))
    )
    stashed = _consume_detector_inputs(
        lang,
        detector=_PREFETCH_BOILERPLATE_KEY,
        scan_root=path,
        zone_map=None,
    )
    if stashed is not None:
        detector_files, fingerprint = stashed
    else:
        detector_files = _resolve_detector_files(path, lang)
        fingerprint = _file_fingerprint(
            scan_root=path,
            files=detector_files,
            salt=f"boilerplate:{getattr(lang, 'name', '')}:{_detector_tool_key(lang, ('jscpd',), path)}",
        )
    entries: list[dict[str, Any]] | None = (
        _load_cached_boilerplate_entries(cache, fingerprint=fingerprint)
        if isinstance(cache, dict)
        else None
    )
    if entries is None:
        prefetched = _consume_prefetch_result(lang, _PREFETCH_BOILERPLATE_KEY)
        if prefetched is _NO_PREFETCH:
            entries = detect_with_jscpd(path)
        else:
            entries = prefetched if isinstance(prefetched, list) else None
        if isinstance(cache, dict) and entries is not None:
            _store_cached_boilerplate_entries(
                cache,
                fingerprint=fingerprint,
                entries=entries,
            )
    if entries is None:
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="boilerplate_duplication",
                status="reduced",
                confidence=0.0,
                summary=(
                    "Boilerplate duplication was not measured: jscpd produced "
                    "no usable report."
                ),
                impact=(
                    "Repeated code blocks in this language are unreported, so "
                    "duplication evidence and the duplication score may be "
                    "incomplete."
                ),
                remediation=(
                    "Verify that jscpd can run on this path and emit its JSON "
                    "report, then rerun the scan."
                ),
                tool="jscpd",
                reason="jscpd_unavailable",
            ),
        )
        return [], {}
    entries = _filter_boilerplate_entries_by_zone(
        entries, lang.zone_map, scan_root=path
    )
    minimum_lines = max(1, int(getattr(lang, "boilerplate_min_lines", 4)))
    entries = [
        entry
        for entry in entries
        if int(entry.get("window_size", 0)) >= minimum_lines
    ]

    issues: list[Issue] = []
    for entry in entries:
        locations = entry["locations"]
        first = locations[0]
        loc_preview = ", ".join(
            f"{rel_to_project(Path(path) / item['file'])}:{item['line']}"
            for item in locations[:4]
        )
        if len(locations) > 4:
            loc_preview += f", +{len(locations) - 4} more"
        issues.append(
            make_issue(
                "boilerplate_duplication",
                rel_to_project(Path(path) / first["file"]),
                entry["id"],
                tier=3,
                confidence="medium",
                summary=(
                    f"Boilerplate block repeated across {entry['distinct_files']} files "
                    f"(window {entry['window_size']} lines): {loc_preview}"
                ),
                detail={
                    "distinct_files": entry["distinct_files"],
                    "window_size": entry["window_size"],
                    "locations": locations,
                    "sample": entry["sample"],
                },
            )
        )

    if issues:
        log(f"         boilerplate duplication: {len(issues)} clusters")
    distinct_files = len({loc["file"] for entry in entries for loc in entry["locations"]})
    return issues, {"boilerplate_duplication": distinct_files}


def _unreadable_file_count(scanned: object) -> int:
    """Files the security detector could not read, carried on its scan count.

    Injectable detector doubles return a plain ``int``; only the real detector
    attaches ``.skipped`` (see ``SecurityScanCount``), so an unknown shape reads
    as "nothing skipped" rather than inventing reduced coverage.
    """
    try:
        return max(0, int(getattr(scanned, "skipped", 0)))
    except (TypeError, ValueError):
        return 0


_SECURITY_GENERIC_CACHE_DETECTOR = "security_generic"
_SECURITY_GENERIC_SKIPPED_KEY = "skipped"


def _security_generic_cache(
    review_cache: object, lang_name: str
) -> dict[str, object] | None:
    """Cache slot for the cross-language (generic) security detector.

    Kept apart from the language-specific ``security`` slot: that slot's store
    clears its payload whenever the language result is degraded (e.g. bandit
    missing), which must not wipe a complete generic result and re-run it on
    every unchanged scan.  Both slots are keyed by the same fingerprint.
    """
    return _detector_cache(review_cache, _SECURITY_GENERIC_CACHE_DETECTOR, lang_name)


def _cached_unreadable_file_count(cache: dict[str, object]) -> int:
    """Replay the skipped-file count stored beside the cached generic entries."""
    raw_count = cache.get(_SECURITY_GENERIC_SKIPPED_KEY, 0)
    if not isinstance(raw_count, (str, bytes, int, float)):
        return 0
    try:
        return max(0, int(raw_count))
    except (TypeError, ValueError):
        return 0


def phase_security(
    path: Path,
    lang: LangRuntimeContract,
    *,
    detect_security_issues: Callable[..., tuple[list[DetectorEntry], int]] = (
        _detect_security_issues_default
    ),
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect security issues (cross-language + lang-specific)."""
    zone_map = lang.zone_map
    stashed = _consume_detector_inputs(
        lang,
        detector=_PREFETCH_SECURITY_KEY,
        scan_root=path,
        zone_map=zone_map,
    )
    if stashed is not None:
        files, security_fingerprint = stashed
    else:
        files = lang.file_finder(path) if lang.file_finder else []
        security_fingerprint = _file_fingerprint(
            scan_root=path,
            files=files,
            zone_map=zone_map,
            include_zone=True,
            salt=f"security:{getattr(lang, 'name', '')}:{_security_tool_key(lang, path)}",
        )
    review_cache = getattr(lang, "review_cache", None)
    lang_name = str(getattr(lang, "name", ""))
    security_cache = _security_cache(review_cache, lang_name)
    generic_cache = _security_generic_cache(review_cache, lang_name)
    generic_result = (
        _load_cached_security_result(
            generic_cache,
            fingerprint=security_fingerprint,
        )
        if isinstance(generic_cache, dict)
        else None
    )
    if generic_result is not None:
        entries = list(generic_result.entries)
        cross_lang_scanned = generic_result.files_scanned
        assert isinstance(generic_cache, dict)
        skipped_files = _cached_unreadable_file_count(generic_cache)
    else:
        entries, cross_lang_scanned = detect_security_issues(
            files,
            zone_map,
            lang.name,
            scan_root=path,
        )
        skipped_files = _unreadable_file_count(cross_lang_scanned)
        if isinstance(generic_cache, dict):
            _store_cached_security_result(
                generic_cache,
                fingerprint=security_fingerprint,
                result=LangSecurityResult(
                    entries=list(entries),
                    files_scanned=max(0, int(cross_lang_scanned)),
                ),
            )
            generic_cache[_SECURITY_GENERIC_SKIPPED_KEY] = skipped_files
    lang_scanned = 0

    lang_result = (
        _load_cached_security_result(
            security_cache,
            fingerprint=security_fingerprint,
        )
        if isinstance(security_cache, dict)
        else None
    )
    if lang_result is None:
        prefetched = _consume_prefetch_result(lang, _PREFETCH_SECURITY_KEY)
        lang_result = prefetched if isinstance(prefetched, LangSecurityResult) else None
        if lang_result is None:
            lang_result = lang.detect_lang_security_detailed(files, zone_map)
        if isinstance(security_cache, dict):
            _store_cached_security_result(
                security_cache,
                fingerprint=security_fingerprint,
                result=lang_result,
            )
    lang_entries = lang_result.entries
    lang_scanned = max(0, int(lang_result.files_scanned))
    _record_detector_coverage(lang, lang_result.coverage)
    entries.extend(lang_entries)

    filtered_entries = _filter_typed_detector_entries(zone_map, entries, "security")
    potential = max(cross_lang_scanned, lang_scanned)

    results = _entries_to_issues(
        "security",
        filtered_entries,
        include_zone=True,
        zone_map=zone_map,
    )
    if skipped_files:
        if results:
            log(
                f"         security: {len(results)} issues "
                f"({potential} files scanned, {skipped_files} unreadable — "
                "coverage reduced)"
            )
        else:
            log(
                f"         security: {skipped_files} unreadable file(s) not "
                f"scanned — no findings in {potential} files scanned "
                "(coverage reduced)"
            )
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="security",
                status="reduced",
                confidence=round(potential / (potential + skipped_files), 2),
                summary=(
                    "Security coverage is partial: "
                    f"{skipped_files} unreadable file(s) were not scanned."
                ),
                impact="Hardcoded secrets in unreadable files are not reported.",
                remediation=(
                    "Fix the file permissions or remove the unreadable path, then rescan."
                ),
                reason="unreadable_files",
            ),
        )
    else:
        _log_phase_summary("security", results, potential, "files scanned")

    coverage_map = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage_map, dict) or "security" not in coverage_map:
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="security",
                status="full",
                confidence=1.0,
                summary="Security coverage complete for enabled detectors.",
            ),
        )

    return results, {"security": potential}


def _record_test_coverage_degradation(
    lang: LangRuntimeContract,
    degradation: HookDegradationTracker,
) -> None:
    """Report test-coverage hook degradation through the scan-coverage channel.

    A missing or failing language hook does not make the detector quiet, it makes
    it generic: ``has_testable_logic`` falls back to "everything is testable", so
    the untested count inflates and the score drops with no visible cause. Both
    failure modes are reported once per phase through ``_record_detector_coverage``
    so they reach the existing "Score Integrity" / coverage-warning surfaces.

    A language that simply has no hook is ``absent``, not degraded, and reports
    nothing — that is the intended behaviour for 23 of the 33 languages.
    """
    for lang_name, error in degradation.load_failures.items():
        lookups = degradation.load_failure_counts.get(lang_name, 0)
        lookup_text = f"{lookups} lookup{'s' if lookups != 1 else ''}"
        detail = f" ({error})" if error else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.5,
                summary=(
                    f"Language hook '{lang_name}' failed to load after {lookup_text}"
                    f"{detail}; generic heuristics treated every production file as "
                    "testable."
                ),
                impact=(
                    "Untested-file counts are inflated and the coverage score is "
                    "lower than the codebase justifies."
                ),
                remediation=(
                    f"Fix the '{lang_name}' language module import error and rerun the scan."
                ),
                tool="",
                reason="hook_load_failed",
            ),
        )

    for hook_name, count in degradation.execution_failure_counts.items():
        files = degradation.execution_failures.get(hook_name, [])
        file_text = f" (first: {', '.join(files)})" if files else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.6,
                summary=(
                    f"'{hook_name}' hook raised on {count} file"
                    f"{'s' if count != 1 else ''}{file_text}; the generic fallback "
                    "was used instead."
                ),
                impact=(
                    "Affected files were classified without the language-aware hook."
                ),
                remediation=(
                    f"Fix the '{hook_name}' hook in the language module and rerun the scan."
                ),
                tool="",
                reason="hook_execution_failed",
            ),
        )


def phase_test_coverage(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect test coverage gaps."""
    lang.external_test_file_count = 0
    zone_map = lang.zone_map
    if zone_map is None:
        return [], {}

    graph = lang.dep_graph or lang.build_dep_graph(path)
    extra = _find_external_test_files(path, lang)
    with hook_degradation_tracker() as degradation:
        entries, potential = detect_test_coverage(
            graph,
            zone_map,
            lang.name,
            extra_test_files=extra or None,
            complexity_map=lang.complexity_map or None,
        )
    _record_test_coverage_degradation(lang, degradation)
    entries = filter_entries(zone_map, entries, "test_coverage")

    results = _entries_to_issues("test_coverage", entries, default_name="")
    scan_root = path.resolve()
    external_test_file_count = sum(
        not Path(test_file).resolve().is_relative_to(scan_root)
        for test_file in extra
    )
    lang.external_test_file_count = external_test_file_count
    note = ""
    if external_test_file_count:
        noun = "file" if external_test_file_count == 1 else "files"
        note = (
            f"{external_test_file_count} external test {noun} "
            "outside the scan path considered"
        )
    _log_phase_summary(
        "test coverage",
        results,
        potential,
        "weighted coverage units",
        note=note,
    )

    return results, {"test_coverage": potential}


def phase_private_imports(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect cross-module private imports."""
    zone_map = lang.zone_map
    graph = lang.dep_graph or lang.build_dep_graph(path)

    entries, potential = lang.detect_private_imports(graph, zone_map)
    filtered_entries = _filter_typed_detector_entries(zone_map, entries, "private_imports")

    results = _entries_to_issues("private_imports", filtered_entries)
    _log_phase_summary("private imports", results, potential, "files scanned")

    return results, {"private_imports": potential}


def phase_subjective_review(
    path: Path,
    lang: LangRuntimeContract,
) -> tuple[list[Issue], dict[str, int]]:
    """Shared phase: detect subjective dimensions needing review.

    Creates one issue per unassessed/stale subjective dimension instead of
    per-file coverage markers.  The per-file review cache is still used by
    ``review --prepare`` to know which files to queue, but does not generate
    individual issues.
    """
    from amussis.engine.contracts.review_dimensions.metadata import (
        default_dimension_keys_for_lang,
        dimension_display_name,
    )

    assessments = lang.subjective_assessments if isinstance(lang.subjective_assessments, dict) else {}
    default_dims = default_dimension_keys_for_lang(lang.name)
    potential = len(default_dims)

    results: list[Issue] = []
    for dim_key in default_dims:
        assessment = assessments.get(dim_key)
        if isinstance(assessment, dict):
            # Mirrors ``_placeholder_assessment`` in
            # ``engine._scoring.subjective.core`` (spelled here: languages
            # must not import ``engine._scoring``): a payload whose score
            # cannot be read as a 0-100 number carries no verdict and the
            # score weights it zero as a placeholder, so it needs the same
            # re-review request as a reset one — otherwise no issue is ever
            # emitted for a dimension the score counts as unmeasured.
            is_placeholder = (
                assessment.get("placeholder") is True
                or assessment.get("source") == "scan_reset_subjective"
                or assessment.get("reset_by") == "scan_reset_subjective"
                or coerce_percent(assessment.get("score")) is None
            )
            if not is_placeholder:
                continue
            reason = "stale"
            summary = (
                f"{dimension_display_name(dim_key, lang_name=lang.name)} — "
                "assessment reset by scan, re-review recommended"
            )
        else:
            reason = "unassessed"
            summary = (
                f"{dimension_display_name(dim_key, lang_name=lang.name)} — "
                "no assessment on record, run `amussis review --prepare`"
            )

        results.append(
            make_issue(
                "subjective_review",
                ".",
                dim_key,
                tier=4,
                confidence="low",
                summary=summary,
                detail={"reason": reason, "dimension": dim_key},
            )
        )

    _log_phase_summary("subjective review", results, potential, "dimensions")

    return results, {"subjective_review": potential}


def phase_signature(
    path: Path,
    lang: LangRuntimeContract,
    *,
    ignore_names: frozenset[str] = frozenset(),
    min_occurrences: int = 3,
) -> tuple[list[Issue], dict[str, int]]:
    """Detect declaration variance without changing other function consumers.

    ``ignore_names`` is the language's idiomatic-name allowlist and
    ``min_occurrences`` its reporting threshold; both are explicit so every
    plugin shares one phase implementation instead of forking it.
    """
    from amussis.engine.detectors.signature import detect_signature_variance

    signature_extractor = getattr(lang, "extract_signature_functions", None)
    if signature_extractor is None:
        functions = _resolve_review_functions(path, lang)
    else:
        try:
            functions = signature_extractor(path)
        except SignatureExtractionUnavailable as error:
            _record_detector_coverage(
                lang,
                DetectorCoverageStatus(
                    detector="signature",
                    status="reduced",
                    confidence=0.0,
                    summary="Signature declarations could not be extracted safely.",
                    impact="No signature conclusions were inferred from fallback function bodies.",
                    remediation="Install the language parser and rerun the scan.",
                    reason=str(error),
                ),
            )
            log(f"         signature analysis unavailable: {error}")
            return [], {}

    issues: list[Issue] = []
    potentials: dict[str, int] = {}

    if ignore_names:
        functions = [
            function
            for function in functions
            if getattr(function, "name", "") not in ignore_names
        ]

    if not functions:
        return issues, potentials

    entries, _total = detect_signature_variance(
        functions, min_occurrences=min_occurrences
    )
    for entry in entries:
        issues.append(
            make_issue(
                "signature",
                entry["files"][0],
                f"signature_variance::{entry['name']}",
                tier=3,
                confidence="medium",
                summary=(
                    f"'{entry['name']}' has {entry['signature_count']} different signatures "
                    f"across {entry['file_count']} files"
                ),
            )
        )
    if entries:
        potentials["signature"] = len(entries)
        log(f"         signature variance: {len(entries)}")

    return issues, potentials


__all__ = [
    "phase_boilerplate_duplication",
    "phase_dupes",
    "phase_private_imports",
    "phase_security",
    "phase_signature",
    "phase_subjective_review",
    "phase_test_coverage",
]
