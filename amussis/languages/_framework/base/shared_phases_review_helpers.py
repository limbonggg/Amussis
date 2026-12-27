"""Extracted helpers for the review-oriented shared detector phases."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.languages._framework.base.shared_phases_helpers import (
    _COVERAGE_LOCK,
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangRuntimeContract,
)


def _boilerplate_issues(
    path: Path,
    entries: list[dict[str, Any]],
) -> list[Issue]:
    """Build boilerplate duplication issues from filtered jscpd entries."""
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
    return issues


def _log_security_skipped_files(
    issue_count: int, potential: int, skipped_files: int
) -> None:
    """Log the security phase summary when unreadable files reduced coverage."""
    if issue_count:
        log(
            f"         security: {issue_count} issues "
            f"({potential} files scanned, {skipped_files} unreadable — "
            "coverage reduced)"
        )
    else:
        log(
            f"         security: {skipped_files} unreadable file(s) not "
            f"scanned — no findings in {potential} files scanned "
            "(coverage reduced)"
        )


def _security_reduced_coverage(
    potential: int, skipped_files: int
) -> DetectorCoverageStatus:
    """Coverage status for a security run that could not read every file."""
    return DetectorCoverageStatus(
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
    )


def _security_full_coverage() -> DetectorCoverageStatus:
    """Coverage status when the security phase recorded no explicit status."""
    return DetectorCoverageStatus(
        detector="security",
        status="full",
        confidence=1.0,
        summary="Security coverage complete for enabled detectors.",
    )


def _record_security_coverage(
    lang: LangRuntimeContract,
    results: list[Issue],
    *,
    potential: int,
    skipped_files: int,
    log_phase_summary: Callable[..., None],
) -> None:
    """Emit the security phase summary and record coverage status.

    ``log_phase_summary`` is injected from the caller's module namespace so
    monkeypatched phase helpers keep taking effect.
    """
    if skipped_files:
        _log_security_skipped_files(len(results), potential, skipped_files)
        _record_detector_coverage(
            lang, _security_reduced_coverage(potential, skipped_files)
        )
    else:
        log_phase_summary("security", results, potential, "files scanned")

    with _COVERAGE_LOCK:
        coverage_map = getattr(lang, "detector_coverage", None)
        if not isinstance(coverage_map, dict) or "security" not in coverage_map:
            _record_detector_coverage(lang, _security_full_coverage())


def _test_coverage_kwargs(
    lang: LangRuntimeContract, extra: set[str]
) -> dict[str, Any]:
    """Assemble the optional keyword arguments for test coverage detection."""
    cache = getattr(lang, "runtime_cache", None)
    cov_metrics = (
        cache.get("coverage_report_metrics") if isinstance(cache, dict) else None
    )
    cov_kwargs: dict[str, Any] = {
        "extra_test_files": extra or None,
        "complexity_map": lang.complexity_map or None,
    }
    if cov_metrics:
        cov_kwargs["coverage_metrics"] = cov_metrics
    return cov_kwargs
