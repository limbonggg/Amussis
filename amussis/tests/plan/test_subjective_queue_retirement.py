"""Pins for retiring synthetic subjective dimension ids from queue semantics.

Dimension health stays visible through status/score surfaces; the queue
itself no longer carries resolvable subjective dimension rows. Resolving
one by its synthetic id refuses with a teaching error naming the
re-review door instead of printing a success line for work that never
changed state.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.engine._plan.operations.workflow_resolution import (
    expand_synthetic_patterns,
    resolvable_synthetic_ids,
    split_synthetic_patterns,
)
from amussis.engine._work_queue.inputs import gather_subjective_items
from amussis.engine._work_queue.synthetic import build_subjective_items
from amussis.state import empty_state


def _assessed_state() -> dict:
    state = empty_state()
    state["dimension_scores"] = {
        "Naming quality": {
            "score": 40.0,
            "strict": 40.0,
            "failing": 1,
            "detectors": {"subjective_assessment": {"dimension_key": "naming_quality"}},
        }
    }
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 40.0,
            "assessed_at": "2026-01-01T00:00:00+00:00",
            "needs_review_refresh": True,
            "refresh_reason": "mechanical_issues_changed",
            "stale_since": "2026-01-02T00:00:00+00:00",
            "placeholder": False,
        }
    }
    state["scan_count"] = 3
    state["scan_history"] = [{"timestamp": "2026-01-01T00:00:00+00:00"}]
    return state


def test_queue_build_omits_synthetic_subjective_dimension_rows() -> None:
    state = _assessed_state()
    items = build_subjective_items(state, {}, threshold=95.0)

    assert items
    assert all(not item["id"].startswith("subjective::") for item in items)
    assert all(
        item["id"] == "subjective_review::.::naming_quality" for item in items
    )


def _objective_marker(state: dict) -> dict:
    state["scan_metadata"] = {
        "source": "scan",
        "python": {"scan_profile": "objective", "last_scan": "2026-01-03T00:00:00+00:00"},
    }
    return state


def test_objective_profile_suppresses_synthesized_subjective_items() -> None:
    state = _objective_marker(_assessed_state())
    assert build_subjective_items(state, {}, threshold=95.0) == []


def test_objective_profile_suppresses_persisted_requests_and_all_queue_callers() -> None:
    state = _objective_marker(_assessed_state())
    request = {
        "id": "subjective_review::.::naming_quality",
        "detector": "subjective_review",
        "file": ".",
        "tier": 4,
        "confidence": "low",
        "status": "open",
        "kind": "issue",
        "summary": "Naming quality needs review",
        "detail": {"dimension": "naming_quality", "reason": "unassessed"},
    }
    issues = {request["id"]: request}
    assert build_subjective_items(state, issues, threshold=95.0) == []
    opts = SimpleNamespace(
        include_subjective=True,
        status="open",
        chronic=False,
        scope=None,
        context=None,
        plan=None,
        scan_path=None,
    )
    state["work_items"] = issues
    assert gather_subjective_items(state, opts, threshold=95.0) == []
    # The snapshot partitions must not re-present the persisted request
    # through the assessment-request lane either.
    from amussis.engine._work_queue.snapshot import build_queue_snapshot

    snapshot = build_queue_snapshot(state, plan=None)
    assert snapshot.all_initial_review_items == ()
    assert snapshot.all_postflight_assessment_items == ()
    # Suppression is presentation only: the persisted request is not deleted.
    assert state["work_items"][request["id"]]["status"] == "open"


def _persisted_request(**overrides) -> dict:
    request = {
        "id": "subjective_review::.::naming_quality",
        "detector": "subjective_review",
        "file": ".",
        "tier": 4,
        "confidence": "low",
        "status": "open",
        "kind": "issue",
        "summary": "Naming quality needs review",
        "detail": {"dimension": "naming_quality", "reason": "stale"},
    }
    request.update(overrides)
    return request


def test_persisted_request_preserves_stored_queue_metadata() -> None:
    """Stored queue fields win; a snapshot build must not overwrite them.

    The dimension computes to 70.0 and the stale reason computes to
    ``initial_review=False``, so every assertion below separates the
    stored value from the computed one.
    """
    state = _assessed_state()
    state["dimension_scores"]["Naming quality"]["score"] = 70.0
    state["dimension_scores"]["Naming quality"]["strict"] = 70.0
    request = _persisted_request(
        subjective_score=42.0,
        initial_review=True,
        primary_command="amussis review --prepare",
    )
    items = build_subjective_items(
        state, {request["id"]: request}, threshold=95.0
    )
    assert len(items) == 1
    assert items[0]["subjective_score"] == 42.0
    assert items[0]["initial_review"] is True
    assert items[0]["primary_command"] == "amussis review --prepare"


def test_persisted_unscored_request_is_not_defaulted_to_a_perfect_score() -> None:
    """Missing fields are enriched, but unscored has no score to invent."""
    state = empty_state()
    request = _persisted_request(
        detail={"dimension": "naming_quality", "reason": "unassessed"},
    )
    items = build_subjective_items(
        state, {request["id"]: request}, threshold=95.0
    )
    # The persisted request passes through even though no dimension is
    # currently wanted in this state.
    assert len(items) == 1
    assert items[0]["subjective_score"] is None
    assert items[0]["initial_review"] is True
    assert items[0]["action_type"] == "manual_fix"
    assert (
        items[0]["primary_command"]
        == "amussis review --prepare --dimensions naming_quality"
    )


def test_no_wanted_dimensions_and_no_persisted_requests_skips_coverage(
    monkeypatch,
) -> None:
    """The empty case must short-circuit before same-cycle coverage work."""
    import amussis.engine._work_queue.synthetic as synthetic_mod

    def _boom(*args, **kwargs):
        raise AssertionError("same-cycle coverage must not run on the empty case")

    monkeypatch.setattr(synthetic_mod, "same_cycle_assessment_coverage", _boom)
    assert build_subjective_items(empty_state(), {}, threshold=95.0) == []


def test_synthetic_split_never_routes_subjective_ids_to_workflow_resolution() -> None:
    synthetic, remaining = split_synthetic_patterns(
        ["subjective::naming_quality", "workflow::create-plan"]
    )

    assert synthetic == ["workflow::create-plan"]
    assert remaining == ["subjective::naming_quality"]


def test_expand_synthetic_patterns_refuses_subjective_ids_with_rereview_door() -> None:
    plan = {"queue_order": ["subjective::naming_quality"], "clusters": {}}

    with pytest.raises(UsageError) as excinfo:
        expand_synthetic_patterns(
            ["subjective::naming_quality"], resolvable_synthetic_ids(plan)  # type: ignore[arg-type]
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    message = str(excinfo.value)
    assert "subjective::naming_quality" in message
    assert "review --prepare" in message


def test_expand_synthetic_patterns_refuses_subjective_glob_with_rereview_door() -> None:
    plan = {"queue_order": ["subjective::naming_quality"], "clusters": {}}

    with pytest.raises(UsageError) as excinfo:
        expand_synthetic_patterns(
            ["subjective::*"], resolvable_synthetic_ids(plan)  # type: ignore[arg-type]
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "review --prepare" in str(excinfo.value)


def test_resolvable_synthetic_ids_excludes_subjective_dimension_rows() -> None:
    plan = {
        "queue_order": ["subjective::naming_quality", "workflow::create-plan"],
        "clusters": {"auto/initial-review": {"issue_ids": ["subjective::logic_clarity"]}},
    }

    resolvable = resolvable_synthetic_ids(plan)  # type: ignore[arg-type]

    assert "workflow::create-plan" in resolvable
    assert "subjective::naming_quality" not in resolvable
    assert "subjective::logic_clarity" not in resolvable
