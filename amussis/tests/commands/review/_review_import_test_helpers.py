"""Shared render-stubbing helper for review import tests."""

from __future__ import annotations

from typing import Any


def stub_result_rendering(
    monkeypatch: Any,
    results_mod: Any,
    *,
    write_query: Any,
) -> None:
    """Stub report-rendering calls made by review import outcome paths."""
    monkeypatch.setattr(
        results_mod.narrative_core,
        "compute_narrative",
        lambda *_a, **_k: {},
    )
    monkeypatch.setattr(
        results_mod, "print_skipped_validation_details", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "print_assessments_summary", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "print_open_review_summary", lambda *_a, **_k: "amussis next"
    )
    monkeypatch.setattr(
        results_mod,
        "print_review_import_scores_and_integrity",
        lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        results_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(results_mod, "write_query", write_query)


__all__ = ["stub_result_rendering"]
