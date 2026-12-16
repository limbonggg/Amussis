"""Detector/fixer factory helpers for generic language plugins."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.engine.contracts.issues import Issue, make_issue
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
)
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_detect import (
    FileFinder,
    make_detect_fn,
    run_tool_for_path,
    tool_failure_message,
)
from amussis.languages._framework.generic_parts.tool_exclusions import (
    drop_excluded_entries,
)
from amussis.languages._framework.generic_parts.tool_files import scanned_file_count
from amussis.languages._framework.generic_parts.tool_fixer import make_generic_fixer
from amussis.languages._framework.generic_parts.tool_identity import (
    entry_issue_detail,
    tool_entry_name,
)
from amussis.languages._framework.generic_parts.tool_result import (
    AcceptedExitCodes,
    ToolRunResult,
)
from amussis.languages._framework.generic_parts.tool_runner import run_tool_result


def _record_tool_failure_coverage(
    lang: Any,
    *,
    detector: str,
    label: str,
    result: ToolRunResult,
) -> None:
    """Attach reduced-coverage metadata when generic detector tooling fails."""
    if result.status != "error":
        return

    # A consent refusal's remediation is the refusal itself: it names the
    # exact --allow-tool-execution flag(s) that would let the tool run.
    remediation = (
        result.message
        if result.error_kind == TOOL_EXECUTION_REFUSED_KIND and result.message
        else "Install/fix the tool command and rerun scan."
    )
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector=detector,
            status="reduced",
            confidence=0.0,
            summary=f"{label} tooling unavailable ({result.error_kind or 'error'})",
            impact="Detector results may be under-reported for this scan.",
            remediation=remediation,
            tool=label,
            reason=result.error_kind or "tool_error",
        ),
    )


def _measured_potential(
    finder: FileFinder | None,
    run_path: Path,
    lang: Any,
    meta: dict[str, Any],
) -> int:
    """Header potential from measured files, independent of parsed findings."""
    measured = scanned_file_count(finder, run_path, lang)
    if measured is not None:
        return measured
    meta_potential = meta.get("potential")
    if isinstance(meta_potential, int) and not isinstance(meta_potential, bool):
        return meta_potential if meta_potential > 0 else 0
    return 0


def _entries_to_issues(
    entries: list[dict[str, Any]],
    *,
    smell_id: str,
    tier: int,
    confidence: str,
) -> list[Issue]:
    return [
        make_issue(
            smell_id,
            entry["file"],
            tool_entry_name(entry, smell_id),
            tier=tier,
            confidence=str(entry.get("confidence") or confidence),
            summary=str(entry.get("summary") or entry["message"]),
            detail=entry_issue_detail(entry),
        )
        for entry in entries
    ]


def make_tool_phase(
    label: str,
    cmd: str,
    fmt: str,
    smell_id: str,
    tier: int,
    *,
    confidence: str = "medium",
    cwd_fn: Callable[[Path, Any], Path] | None = None,
    capabilities: tuple[str, ...] | list[str] | set[str] | frozenset[str] | None = None,
    file_finder: FileFinder | None = None,
    target_files: bool = False,
    accepted_exit_codes: AcceptedExitCodes = None,
) -> DetectorPhase:
    """Create a DetectorPhase that runs an external tool and parses output.

    *capabilities* is forwarded to :func:`run_tool_for_path` and recorded
    on the phase (empty tuple = explicitly inert tool; ``None`` = no
    declaration, refused in untrusted mode, unchanged in trusted mode).
    *file_finder* supplies the measured denominator (post discovery/zone
    exclusions) and target-file arguments when *target_files* is true.
    """
    parser = PARSERS[fmt]
    declared: tuple[str, ...] | None = (
        tuple(capabilities)
        if isinstance(capabilities, (list, tuple, set, frozenset))
        else None
    )

    def run(path: Path, lang: Any) -> tuple[list[Issue], dict[str, int]]:
        run_path = cwd_fn(path, lang).resolve() if cwd_fn is not None else path
        finder = file_finder or getattr(lang, "file_finder", None)
        if target_files:
            run_result = run_tool_for_path(
                cmd,
                run_path,
                parser,
                file_finder=finder,
                target_files=True,
                capabilities=capabilities,
                accepted_exit_codes=accepted_exit_codes,
            )
        elif accepted_exit_codes:
            run_result = run_tool_result(
                cmd,
                run_path,
                parser,
                capabilities=capabilities,
                accepted_exit_codes=accepted_exit_codes,
            )
        else:
            run_result = run_tool_result(
                cmd, run_path, parser, capabilities=capabilities
            )
        if run_result.status == "error":
            _record_tool_failure_coverage(
                lang,
                detector=smell_id,
                label=label,
                result=run_result,
            )
        entries = drop_excluded_entries(
            list(run_result.entries),
            run_path,
            getattr(lang, "exclusions", ()) or (),
        )
        meta = run_result.meta if isinstance(run_result.meta, dict) else {}
        potential = _measured_potential(finder, run_path, lang, meta)
        if run_result.status == "error":
            if not entries:
                return [], {}
            return (
                _entries_to_issues(
                    entries, smell_id=smell_id, tier=tier, confidence=confidence
                ),
                {smell_id: potential},
            )
        issues = _entries_to_issues(
            entries, smell_id=smell_id, tier=tier, confidence=confidence
        )
        return issues, {smell_id: potential}

    return DetectorPhase(
        label, run, detector_ids=(smell_id,), tool_capabilities=declared
    )


__all__ = [
    "make_detect_fn",
    "make_generic_fixer",
    "make_tool_phase",
    "tool_entry_name",
    "tool_failure_message",
]
