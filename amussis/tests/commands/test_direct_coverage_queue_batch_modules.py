"""Behavioural tests for the review batch/queue split modules.

These modules used to be covered only by ``assert callable(module.attr)``
inventory checks, which cannot fail when the module is gutted. Each test below
drives the real function with a real input and asserts the observable effect:
a returned payload, a mutated document, a written artifact, or a raised error.
"""

from __future__ import annotations

import io
from contextlib import redirect_stderr
from pathlib import Path

import pytest

from amussis.app.commands.helpers.guardrails import print_triage_guardrail_info
from amussis.intelligence.review.batch.merge import merge_batch_results
from amussis.intelligence.review.batch.scope import validate_runner
from amussis.base.exception_sets import CommandError
from amussis.intelligence.review.coordinator import (
    build_review_session_baseline,
    evaluate_session_baseline_drift,
)
from amussis.intelligence.review.runtime.paths import runtime_project_root
from amussis.intelligence.review.state_payloads import subjective_assessment_store
from amussis.intelligence.review.issue_merge import merge_list_fields


def test_merge_list_fields_deduplicates_and_preserves_target_order() -> None:
    target = {"patterns": ["a"]}
    source = {"patterns": ["b", "a"]}

    merge_list_fields(target, source, ["patterns"])

    assert target["patterns"] == ["a", "b"]


def test_merge_list_fields_leaves_unlisted_fields_alone() -> None:
    target = {"patterns": ["a"], "notes": ["kept"]}
    source = {"patterns": ["b"], "notes": ["dropped"]}

    merge_list_fields(target, source, ["patterns"])

    assert target["notes"] == ["kept"]


def test_runtime_project_root_honours_the_explicit_override(tmp_path: Path) -> None:
    assert runtime_project_root(project_root_override=tmp_path) == tmp_path


def test_subjective_assessment_store_returns_empty_mapping_for_empty_state() -> None:
    assert subjective_assessment_store({}) == {}


def test_subjective_assessment_store_normalizes_the_recorded_assessment() -> None:
    store = subjective_assessment_store(
        {"subjective_assessments": {"naming_quality": {"score": 90, "source": "holistic"}}}
    )

    assert store == {"naming_quality": {"score": 90, "source": "holistic"}}


def test_merge_batch_results_of_nothing_reports_zero_batches() -> None:
    merged = merge_batch_results(
        [], abstraction_sub_axes=(), abstraction_component_names={}
    )

    assert merged["assessments"] == {}
    assert merged["issues"] == []
    assert merged["review_quality"]["batch_count"] == 0


def test_validate_runner_rejects_an_unsupported_runner() -> None:
    with pytest.raises(CommandError, match="unsupported runner 'bogus'"):
        validate_runner("bogus", colorize_fn=lambda text, _color: text)


def test_review_session_baseline_records_the_scan_count_and_hashes(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    state = {"issues": {}, "scan_count": 1}
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}

    baseline = build_review_session_baseline(state=state, packet=packet, project_root=tmp_path)

    assert baseline["scan_count"] == 1
    assert set(baseline) >= {"state_sha256", "blind_packet_semantic_sha256"}


def test_review_session_baseline_drift_is_empty_for_an_unchanged_session(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    state = {"issues": {}, "scan_count": 1}
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}
    baseline = build_review_session_baseline(state=state, packet=packet, project_root=tmp_path)

    drift = evaluate_session_baseline_drift(
        expected=baseline, state=state, packet=packet, project_root=tmp_path
    )

    assert drift == []


def test_review_session_baseline_drift_names_the_changed_scan_count(tmp_path: Path) -> None:
    """A rescan between packet issue and submit must be reported, not silently accepted."""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    packet = {"files": ["a.py"], "dimensions": ["naming_quality"]}
    baseline = build_review_session_baseline(
        state={"issues": {}, "scan_count": 1}, packet=packet, project_root=tmp_path
    )

    drift = evaluate_session_baseline_drift(
        expected=baseline,
        state={"issues": {}, "scan_count": 2},
        packet=packet,
        project_root=tmp_path,
    )

    assert any("scan_count changed" in reason for reason in drift)


def test_triage_guardrail_info_reports_nothing_without_a_plan() -> None:
    assert print_triage_guardrail_info() is False
