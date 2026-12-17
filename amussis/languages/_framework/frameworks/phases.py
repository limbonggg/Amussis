"""DetectorPhase factories for framework specs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.base.output.terminal import log as _log
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
    LangRuntimeContract,
)
from amussis.languages._framework.generic_parts.tool_factories import make_tool_phase
from amussis.state_io import Issue

from .detection import detect_ecosystem_frameworks
from .registry import ensure_builtin_specs_loaded, list_framework_specs
from .types import FrameworkSpec, ScannerRule, ToolIntegration


def _has_capability(lang: LangRuntimeContract, cap: str) -> bool:
    key = str(cap or "").strip()
    if not key:
        return True
    if key == "dep_graph":
        return getattr(lang, "dep_graph", None) is not None
    if key == "zone_map":
        return getattr(lang, "zone_map", None) is not None
    if key == "file_finder":
        return callable(getattr(lang, "file_finder", None))
    return bool(getattr(lang, key, None))


def _record_capability_degradation(
    lang: Any,
    *,
    detector: str,
    rule_id: str,
    missing: list[str],
) -> None:
    """Record reduced coverage metadata when a framework rule cannot run."""
    if not missing:
        return
    summary = (
        f"Skipped {detector} framework rule '{rule_id}' (missing: {', '.join(missing)})."
    )
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector=detector,
            status="reduced",
            confidence=0.5,
            summary=summary,
            impact="Some framework-specific issues may be under-reported for this scan.",
            remediation="Enable the required language capabilities and rerun scan.",
            reason="missing_capability",
        ),
    )


def _record_manifest_degradation(lang: Any, *, detector: str) -> None:
    """Record reduced coverage when a present package.json cannot be read."""
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector=detector,
            status="reduced",
            confidence=0.5,
            summary=(
                f"Skipped {detector}: package.json could not be read or parsed, "
                "so framework absence is unproven."
            ),
            impact="Framework-specific issues may be under-reported for this scan.",
            remediation="Fix package.json and rerun scan.",
            reason="manifest_unreadable",
        ),
    )


def _run_scanner_rules(
    scan_root: Path,
    lang: LangRuntimeContract,
    *,
    detector: str,
    rules: tuple[ScannerRule, ...],
) -> tuple[list[Issue], int]:
    issues: list[Issue] = []
    potential = 0

    for rule in rules:
        scan_fn = rule.scan
        issue_factory = rule.issue_factory
        if scan_fn is None or issue_factory is None:
            continue

        missing = [cap for cap in rule.requires if not _has_capability(lang, cap)]
        if missing:
            _record_capability_degradation(
                lang,
                detector=detector,
                rule_id=rule.id,
                missing=missing,
            )
            continue

        entries, scanned = scan_fn(scan_root, lang)
        potential = max(potential, int(scanned or 0))
        for entry in entries:
            issues.append(issue_factory(entry))
        if entries and rule.log_message:
            _log(rule.log_message(len(entries)))

    return issues, potential


def _framework_smells_phase(spec: FrameworkSpec) -> DetectorPhase:
    label = f"{spec.label} framework smells"

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        detection = detect_ecosystem_frameworks(path, lang, spec.ecosystem)
        if spec.id not in detection.present:
            if detection.manifest_error is not None:
                _record_manifest_degradation(lang, detector=spec.id)
                return [], {}
            # Framework detection proved non-applicability: the scanners did
            # no work, but the declared detector is completely accounted for.
            return [], {spec.id: 0}

        scan_root = detection.package_root
        issues, potential = _run_scanner_rules(
            scan_root,
            lang,
            detector=spec.id,
            rules=spec.scanners,
        )
        return issues, ({spec.id: potential} if potential > 0 else {})

    return DetectorPhase(label, run, detector_ids=(spec.id,))


def _framework_tool_phase(spec: FrameworkSpec, tool: ToolIntegration) -> DetectorPhase:
    tool_phase = make_tool_phase(
        tool.label,
        tool.cmd,
        tool.fmt,
        tool.id,
        tool.tier,
        confidence=tool.confidence,
        capabilities=tool.capabilities,
        accepted_exit_codes=tool.accepted_exit_codes,
    )
    tool_phase.slow = bool(tool.slow)

    def run(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        detection = detect_ecosystem_frameworks(path, lang, spec.ecosystem)
        if spec.id not in detection.present:
            if detection.manifest_error is not None:
                _record_manifest_degradation(lang, detector=tool.id)
                return [], {}
            # Same proven non-applicability contract as the smells phase.
            return [], {tool.id: 0}

        scan_root = detection.package_root
        command = tool.cmd_resolver(scan_root) if tool.cmd_resolver else None
        if command is None or command == tool.cmd:
            return tool_phase.run(scan_root, lang)
        resolved_phase = make_tool_phase(
            tool.label, command, tool.fmt, tool.id, tool.tier,
            confidence=tool.confidence,
            capabilities=tool.capabilities,
            accepted_exit_codes=tool.accepted_exit_codes,
        )
        return resolved_phase.run(scan_root, lang)

    return DetectorPhase(
        tool_phase.label,
        run,
        slow=tool_phase.slow,
        detector_ids=tool_phase.detector_ids,
        tool_capabilities=tool_phase.tool_capabilities,
    )


def framework_phases(lang_name: str) -> list[DetectorPhase]:
    """Return all framework phases for a language plugin."""
    del lang_name
    ensure_builtin_specs_loaded()

    phases: list[DetectorPhase] = []
    for spec in list_framework_specs().values():
        # Detection-only specs (astro/svelte/vue) keep registering their
        # source extensions and presence evidence without contributing
        # no-op detector phases that can never emit a measurement.
        if spec.scanners:
            phases.append(_framework_smells_phase(spec))
        for tool in spec.tools:
            phases.append(_framework_tool_phase(spec, tool))
    return phases


__all__ = ["framework_phases"]
