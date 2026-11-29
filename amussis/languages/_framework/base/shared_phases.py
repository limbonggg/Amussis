"""Shared detector phase runners reused by language configs."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import log
from amussis.engine.detectors.security.detector import (
    detect_security_issues as _detect_security_issues_default,
)
from amussis.languages._framework.base.types import DetectorEntry, LangRuntimeContract
from amussis.state_io import Issue

from .shared_phases_helpers import (
    _find_external_test_files,
    _log_phase_summary as _log_phase_summary_impl,
)
from .shared_phases_review import (
    phase_boilerplate_duplication,
    phase_dupes,
    phase_security as _phase_security_review,
    phase_private_imports,
    phase_signature,
    phase_subjective_review,
    phase_test_coverage,
)
from .shared_phases_structural import (
    make_structural_coupling_phase_pair,
    run_coupling_phase,
    run_structural_phase,
)

def find_external_test_files(path: Path, lang: LangRuntimeContract) -> set[str]:
    """Compatibility wrapper with patchable get_project_root dependency."""
    return _find_external_test_files(path, lang, get_project_root_fn=get_project_root)


def _log_phase_summary(label: str, results: list[Issue], potential: int, unit: str) -> None:
    """Compatibility wrapper with patchable module-level logger."""
    _log_phase_summary_impl(label, results, potential, unit, log_fn=log)


def phase_security(
    path: Path,
    lang: LangRuntimeContract,
    *,
    detect_security_issues: Callable[..., tuple[list[DetectorEntry], int]] = (
        _detect_security_issues_default
    ),
) -> tuple[list[Issue], dict[str, int]]:
    """Compatibility wrapper with an explicit security detector dependency."""
    return _phase_security_review(
        path,
        lang,
        detect_security_issues=detect_security_issues,
    )


__all__ = [
    "find_external_test_files",
    "make_structural_coupling_phase_pair",
    "phase_boilerplate_duplication",
    "phase_dupes",
    "phase_private_imports",
    "phase_security",
    "phase_signature",
    "phase_subjective_review",
    "phase_test_coverage",
    "run_coupling_phase",
    "run_structural_phase",
]
