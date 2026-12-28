"""Shared inputs for scan reporting subjective-path tests."""

from __future__ import annotations

import amussis.app.output.dimensions as scan_reporting_dimensions_mod


def penalized_reset_path_state() -> dict:
    return {
        "issues": {},
        "scan_path": ".",
        "strict_score": 94.0,
        "subjective_integrity": {
            "status": "penalized",
            "target_score": 95.0,
            "matched_count": 2,
            "matched_dimensions": ["naming_quality", "logic_clarity"],
            "reset_dimensions": ["naming_quality", "logic_clarity"],
        },
    }


def penalized_reset_dimension_scores() -> dict:
    return {
        "Naming quality": {
            "score": 0.0,
            "strict": 0.0,
            "failing": 0,
            "detectors": {"subjective_assessment": {}},
        },
        "Logic clarity": {
            "score": 0.0,
            "strict": 0.0,
            "failing": 0,
            "detectors": {"subjective_assessment": {}},
        },
    }


def show_penalized_reset_paths() -> None:
    scan_reporting_dimensions_mod.show_subjective_paths_section(
        penalized_reset_path_state(),
        penalized_reset_dimension_scores(),
    )
