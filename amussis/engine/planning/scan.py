"""Issue generation pipeline (phase execution and normalization)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import colorize
from amussis.engine.planning.helpers import is_subjective_phase
from amussis.engine.contracts.zones import (
    ZONE_POLICIES,
    FileZoneMap,
    should_skip_issue,
)
from amussis.languages.framework import (
    DetectorCoverageRecord,
    DetectorPhase,
    LangConfig,
    LangRun,
    auto_detect_lang,
    capability_report,
    clear_review_phase_prefetch,
    get_lang,
    make_lang_run,
    prewarm_review_phase_detectors,
)
from amussis.state_io import Issue

#: ``reason`` marker that identifies a coverage gap caused by a crashed phase.
PHASE_FAILURE_REASON = "phase_error"


@dataclass
class PlanScanOptions:
    """Config object for scan execution behavior."""

    include_slow: bool = True
    zone_overrides: dict[str, str] | None = None
    profile: str = "full"


def _stderr(msg: str, color: str = "dim") -> None:
    print(colorize(msg, color), file=sys.stderr)

def _phase_failure_detail(exc: BaseException) -> str:
    """Render an exception as a single short line naming its type and message."""
    message = " ".join(str(exc).split())
    if len(message) > 200:
        message = message[:197] + "..."
    name = type(exc).__name__
    return f"{name}: {message}" if message else name

def _record_phase_failure(lang: LangRun, label: str, exc: BaseException) -> None:
    """Record a crashed phase as a coverage gap on the language runtime.

    Detector coverage is the channel the scan already persists
    (``persist_scan_coverage`` -> ``state["scan_coverage"]``) and prints, so a
    crashed phase degrades the same way a reduced detector does instead of
    disappearing from the report.  ``confidence`` is 0.0: none of this phase's
    findings are present.
    """
    detail = _phase_failure_detail(exc)
    record: DetectorCoverageRecord = {
        "detector": label,
        "status": "reduced",
        "confidence": 0.0,
        "summary": f"Detector phase '{label}' failed with {detail}.",
        "impact": "Findings this phase would have reported are missing from this scan.",
        "remediation": "Rerun `amussis scan`; if the phase fails again, report it.",
        "tool": "",
        "reason": PHASE_FAILURE_REASON,
    }
    coverage = getattr(lang, "detector_coverage", None)
    if isinstance(coverage, dict):
        coverage[label] = record
    warnings = getattr(lang, "coverage_warnings", None)
    if isinstance(warnings, list) and not any(
        isinstance(entry, dict)
        and entry.get("detector") == label
        and entry.get("reason") == PHASE_FAILURE_REASON
        for entry in warnings
    ):
        warnings.append(dict(record))

def phase_failures(lang: LangRun | None) -> list[DetectorCoverageRecord]:
    """Return the coverage gaps recorded for crashed detector phases."""
    if lang is None:
        return []
    coverage = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage, dict):
        return []
    return [
        dict(payload)
        for payload in coverage.values()
        if isinstance(payload, dict)
        and payload.get("reason") == PHASE_FAILURE_REASON
    ]


def _resolve_lang(
    lang: LangConfig | LangRun | None, project_root: Path
) -> LangConfig | LangRun:
    if lang is not None:
        return lang

    detected = auto_detect_lang(project_root)
    if detected is None:
        # Falling back to ``available_langs()[0]`` here would name a language
        # the project has no files for: the run then scores an empty scan and
        # reports it as the project's quality.  ``cmd_scan`` refuses earlier
        # with an actionable message; this is the backstop for library callers.
        raise ValueError(
            f"could not detect a language under {project_root}: no source files "
            "of any supported language were found; pass an explicit lang"
        )
    return get_lang(detected)


def _build_zone_map(
    path: Path, lang: LangRun, zone_overrides: dict[str, str] | None
) -> None:
    if not (lang.zone_rules and lang.file_finder):
        return

    # ``file_finder`` yields project-root-relative discovery keys, and override
    # keys are stored in that same space by ``amussis zone set``. Anchoring
    # them at the CWD instead escapes the project (``../x/app/foo.py``) whenever
    # the scan runs from a subdirectory, which silently drops every override.
    files = lang.file_finder(path)
    lang.zone_map = FileZoneMap(
        files, lang.zone_rules, rel_fn=rel_to_project, overrides=zone_overrides
    )
    counts = lang.zone_map.counts()
    zone_str = ", ".join(
        f"{zone}: {count}" for zone, count in sorted(counts.items()) if count > 0
    )
    _stderr(f"  Zones: {zone_str}")

    report = capability_report(lang)
    if report is not None:
        present, missing = report
        if present:
            _stderr(f"  Capabilities: {', '.join(present)}")
        if missing:
            _stderr(f"  Not available: {', '.join(missing)}")


def _select_phases(
    lang: LangRun, *, include_slow: bool, profile: str
) -> list[DetectorPhase]:
    active_profile = profile if profile in {"objective", "full", "ci"} else "full"
    phases = lang.phases
    if not include_slow or active_profile == "ci":
        phases = [phase for phase in phases if not phase.slow]
    if active_profile in {"objective", "ci"}:
        phases = [phase for phase in phases if not is_subjective_phase(phase)]
    return phases


def _run_phases(
    path: Path, lang: LangRun, phases: list[DetectorPhase]
) -> tuple[list[Issue], dict[str, int]]:
    issues: list[Issue] = []
    all_potentials: dict[str, int] = {}

    total = len(phases)
    for idx, phase in enumerate(phases, start=1):
        _stderr(f"  [{idx}/{total}] {phase.label}...")
        try:
            phase_issues, phase_potentials = phase.run(path, lang)
            all_potentials.update(phase_potentials)
            issues.extend(phase_issues)
        except Exception as exc:  # noqa: BLE001 - isolation boundary, see below
            # One detector's crash must not discard every other phase's
            # findings: the scan still merges and persists, and the phase is
            # reported as a coverage gap so the result is visibly partial.
            _record_phase_failure(lang, phase.label, exc)
            _stderr(
                f"  [{idx}/{total}] {phase.label} FAILED: "
                f"{_phase_failure_detail(exc)} — continuing with remaining phases.",
                "yellow",
            )

    return issues, all_potentials


def _stamp_issue_context(issues: list[Issue], lang: LangRun) -> None:
    if not issues:
        return

    zone_policies = None
    if lang.zone_map is not None:
        zone_policies = ZONE_POLICIES

    for issue in issues:
        issue["lang"] = lang.name
        if lang.zone_map is None:
            continue

        file_path = issue.get("file", "")
        if issue.get("detector") == "flat_dirs":
            zone = lang.zone_map.get_directory(file_path)
        else:
            zone = lang.zone_map.get(file_path)
        issue["zone"] = zone.value
        policy = zone_policies.get(zone) if zone_policies else None
        if policy and issue.get("detector") in policy.downgrade_detectors:
            issue["confidence"] = "low"


def _filter_zone_skipped_issues(issues: list[Issue], lang: LangRun) -> list[Issue]:
    """Apply zone policy once to every normalized phase result.

    Individual phases often filter their raw entries, but raw entry shapes
    differ (for example, smell findings group matches across files).  A final
    normalized-issue gate prevents a phase omission from admitting generated,
    vendor, or otherwise policy-skipped findings into persistent state.
    """
    if lang.zone_map is None:
        return issues

    filtered: list[Issue] = []
    for issue in issues:
        filepath = issue.get("file")
        detector = issue.get("detector")
        if (
            isinstance(filepath, str)
            and isinstance(detector, str)
            and should_skip_issue(lang.zone_map, filepath, detector)
        ):
            continue
        filtered.append(issue)
    return filtered


def _generate_issues_from_lang(
    path: Path,
    lang: LangRun,
    *,
    include_slow: bool = True,
    zone_overrides: dict[str, str] | None = None,
    profile: str = "full",
) -> tuple[list[Issue], dict[str, int]]:
    """Run detector phases from a LangRun."""
    _build_zone_map(path, lang, zone_overrides)
    phases = _select_phases(lang, include_slow=include_slow, profile=profile)
    try:
        prewarm_review_phase_detectors(path, lang, phases)
    except Exception as exc:  # noqa: BLE001 - prefetch is an optimization
        # Starting the shared review detectors early only overlaps work: the
        # phases run the same detectors synchronously, so nothing is missing
        # from the result. Warn, and keep the scan alive.
        _stderr(
            f"  Phase prefetch unavailable: {_phase_failure_detail(exc)}", "yellow"
        )
    try:
        issues, all_potentials = _run_phases(path, lang, phases)
    finally:
        try:
            clear_review_phase_prefetch(lang)
        except Exception as exc:  # noqa: BLE001 - cleanup must not lose results
            # The phases already ran; a cleanup fault must not discard their
            # findings (nor replace an in-flight KeyboardInterrupt).
            _stderr(
                f"  Phase cleanup failed: {_phase_failure_detail(exc)}", "yellow"
            )
    issues = _filter_zone_skipped_issues(issues, lang)
    _stamp_issue_context(issues, lang)
    _stderr(f"\n  Total: {len(issues)} issues")
    failures = phase_failures(lang)
    if failures:
        labels = ", ".join(str(entry.get("detector", "?")) for entry in failures)
        _stderr(
            f"  Incomplete scan: {len(failures)} phase(s) failed ({labels}).",
            "yellow",
        )
    return issues, all_potentials


def generate_issues(
    path: Path,
    lang: LangConfig | LangRun | None = None,
    *,
    options: PlanScanOptions | None = None,
) -> tuple[list[Issue], dict[str, int]]:
    """Run all detectors and convert results to normalized issues."""
    resolved_options = options or PlanScanOptions()

    resolved_lang = _resolve_lang(lang, get_project_root())
    runtime_lang = make_lang_run(resolved_lang)
    return _generate_issues_from_lang(
        path,
        runtime_lang,
        include_slow=resolved_options.include_slow,
        zone_overrides=resolved_options.zone_overrides,
        profile=resolved_options.profile,
    )
