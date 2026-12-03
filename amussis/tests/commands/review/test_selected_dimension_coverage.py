"""Trusted imports must cover their selected dimensions, not every language dimension."""

from __future__ import annotations

import pytest

from amussis.intelligence.review.batch.scope import (
    enforce_trusted_import_coverage_gate,
    missing_scored_dimensions,
    scored_dimensions_for_lang,
)
from amussis.base.exception_sets import UsageError


def _enforce(assessed: list[str], selected: list[str], scored: list[str]) -> None:
    enforce_trusted_import_coverage_gate(
        missing_dims=missing_scored_dimensions(
            selected_dims=assessed, scored_dims=scored,
        ),
        selected_dims=selected,
        allow_partial=False,
        scan_path=".",
        colorize_fn=lambda text, _tone: text,
    )


def test_complete_explicit_eighteen_dimension_selection_passes() -> None:
    scored = scored_dimensions_for_lang("php")
    selected = [
        dimension for dimension in scored
        if dimension not in {"initialization_coupling", "incomplete_migration"}
    ]
    assert len(scored) == 20
    assert len(selected) == 18

    _enforce(selected, selected, scored)


def test_missing_selected_dimension_still_blocks(capsys) -> None:
    with pytest.raises(UsageError, match="incomplete selected-dimension coverage"):
        _enforce(
            ["naming_quality"],
            ["naming_quality", "logic_clarity"],
            ["naming_quality", "logic_clarity", "type_safety"],
        )

    err = capsys.readouterr().err
    assert "Missing dimensions: logic_clarity" in err
    assert "type_safety" not in err


def test_full_default_dimension_selection_remains_fail_closed() -> None:
    scored = scored_dimensions_for_lang("php")

    with pytest.raises(UsageError, match="incomplete selected-dimension coverage"):
        _enforce(scored[:-1], scored, scored)

