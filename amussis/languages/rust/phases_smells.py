"""Rust smells phase runner."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine._state.schema_types_issues import Issue
from amussis.engine.contracts.zones import adjust_potential
from amussis.languages._framework.base.smell_contracts import normalize_smell_entries
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages._framework.issue_factories import make_smell_issues
from amussis.languages.rust.detectors.smells import detect_smells


def phase_smells(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run Rust-specific smell detectors and normalize them into issues."""
    smell_entries, total_smell_files = detect_smells(path)
    normalized_smells = normalize_smell_entries(smell_entries)
    results = make_smell_issues(
        [entry.to_mapping() for entry in normalized_smells],
        log,
    )
    return results, {
        "smells": adjust_potential(lang.zone_map, total_smell_files),
    }


__all__ = ["phase_smells"]
