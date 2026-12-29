"""Pure helpers for generic-plugin capability reporting.

Kept outside ``capabilities`` so the stateful capability entrypoints and the
runtime predicates they consult stay together in one module.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from amussis.languages._framework.base.types import DetectorCoverageStatus


def ordered_labels(labels_per_spec: Iterable[Iterable[str]]) -> tuple[str, ...]:
    ordered: dict[str, None] = {}
    for labels in labels_per_spec:
        for label in labels:
            ordered.setdefault(label, None)
    return tuple(ordered)


def has_declared_surface(
    phases: tuple[str, ...], complexity_signals: bool, extraction_fallback: bool
) -> bool:
    return bool(phases or complexity_signals or extraction_fallback)


def present_phase_labels(cfg: Any) -> set[str]:
    return {phase.label for phase in getattr(cfg, "phases", ()) or ()}


def missing_phase_labels(
    phases: tuple[str, ...], present_labels: set[str]
) -> list[str]:
    return [label for label in phases if label not in present_labels]


def reduced_coverage_record(
    coverage: tuple[str, float],
    *,
    summary: str,
    impact: str,
    remediation: str,
    reason: str,
) -> DetectorCoverageStatus:
    detector, confidence = coverage
    return DetectorCoverageStatus(
        detector=detector,
        status="reduced",
        confidence=confidence,
        summary=summary,
        impact=impact,
        remediation=remediation,
        reason=reason,
    )


def phase_loss_record(
    label: str,
    coverage: tuple[str, float],
    *,
    remediation: str,
    reason: str,
) -> DetectorCoverageStatus:
    return reduced_coverage_record(
        coverage,
        summary=(
            f"{label} did not run: the tree-sitter extras are not "
            "installed, so its phase was never registered."
        ),
        impact=(
            f"{label} findings are missing from this scan; their clean "
            "result is not evidence of clean code."
        ),
        remediation=remediation,
        reason=reason,
    )


def phase_loss_records(
    phases: tuple[str, ...],
    coverage_by_label: dict[str, tuple[str, float]],
    present_labels: set[str],
    *,
    remediation: str,
    reason: str,
) -> list[DetectorCoverageStatus]:
    records: list[DetectorCoverageStatus] = []
    for label in phases:
        coverage = coverage_by_label.get(label)
        if coverage is not None and label not in present_labels:
            records.append(
                phase_loss_record(
                    label, coverage, remediation=remediation, reason=reason
                )
            )
    return records


def absent_extras_losses(
    *,
    complexity_signals: bool,
    extraction_fallback: bool,
    complexity_label: str,
    fallback_label: str,
) -> list[str]:
    losses: list[str] = []
    if complexity_signals:
        losses.append(complexity_label)
    if extraction_fallback:
        losses.append(fallback_label)
    return losses


def custom_tool_labels(
    phases: Iterable[Any], shared_phase_labels: frozenset[str]
) -> tuple[str, ...]:
    return tuple(
        phase.label for phase in phases if phase.label not in shared_phase_labels
    )


def custom_phase_labels(
    phases: Iterable[Any],
    shared_phase_labels: frozenset[str],
    tool_labels: tuple[str, ...],
) -> list[str]:
    return [
        phase.label
        for phase in phases
        if phase.label not in shared_phase_labels
        and phase.label not in tool_labels
    ]


def shallow_capability_lists(
    phases: Iterable[Any],
    *,
    optional_missing: list[str],
    tool_labels: tuple[str, ...] | None,
    has_fixers: bool,
    has_import_analysis: bool,
    has_function_extraction: bool,
    shared_phase_labels: frozenset[str],
) -> tuple[list[str], list[str]]:
    phases = tuple(phases)
    phase_labels = {p.label for p in phases}
    present: list[str] = []
    missing: list[str] = []

    def check(condition: bool, label: str) -> None:
        (present if condition else missing).append(label)

    resolved_tool_labels = (
        tool_labels
        if tool_labels is not None
        else custom_tool_labels(phases, shared_phase_labels)
    )
    check(
        bool(resolved_tool_labels),
        (
            f"linting ({', '.join(resolved_tool_labels)})"
            if resolved_tool_labels
            else "linting"
        ),
    )
    custom_labels = custom_phase_labels(
        phases, shared_phase_labels, resolved_tool_labels
    )
    if custom_labels:
        present.append(f"custom detectors ({', '.join(custom_labels)})")
    check(has_fixers, "auto-fix")
    check(has_import_analysis, "import analysis")
    check(has_function_extraction, "function extraction")
    check("Security" in phase_labels, "security scan")
    check("Boilerplate duplication" in phase_labels, "boilerplate detection")
    check("Subjective review" in phase_labels, "design review")
    missing.extend(optional_missing)
    return present, missing


def complexity_signal_loss_record(
    coverage: tuple[str, float], *, remediation: str, reason: str
) -> DetectorCoverageStatus:
    return reduced_coverage_record(
        coverage,
        summary=(
            "Tree-sitter complexity signals did not run: the tree-sitter "
            "extras are not installed, so structural analysis used its "
            "regex signals only."
        ),
        impact=(
            "Nesting depth, long-function, cyclomatic-complexity, "
            "parameter-count and callback-depth findings are missing "
            "from this scan."
        ),
        remediation=remediation,
        reason=reason,
    )


def extraction_fallback_loss_record(
    coverage: tuple[str, float], *, remediation: str, reason: str
) -> DetectorCoverageStatus:
    return reduced_coverage_record(
        coverage,
        summary=(
            "Function extraction ran on the regex fallback: the "
            "tree-sitter extras are not installed, so declarations "
            "were recovered without a grammar."
        ),
        impact=(
            "Signature and structural conclusions rest on regex-extracted "
            "declarations, which miss call- and nesting-shaped "
            "declarations a grammar resolves."
        ),
        remediation=remediation,
        reason=reason,
    )
