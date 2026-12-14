"""Execution queue defaults must agree with the resolved strict target."""

from __future__ import annotations

import pytest

from amussis.engine._work_queue.context import queue_context
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.plan_policy import build_execution_queue


def _state(target: float = 85.0) -> dict:
    return {
        "issues": {
            "unused::src/a.py::x": {
                "id": "unused::src/a.py::x",
                "detector": "unused",
                "status": "open",
                "file": "src/a.py",
                "tier": 1,
                "confidence": "high",
                "summary": "unused import",
                "detail": {},
            }
        },
        "scan_count": 5,
        "subjective_integrity": {"target_score": target},
        "dimension_scores": {
            "Naming quality": {
                "score": 90.0,
                "strict": 90.0,
                "checks": 10,
                "failing": 0,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"}
                },
            }
        },
        "subjective_assessments": {
            "naming_quality": {"score": 90.0, "needs_review_refresh": True}
        },
    }


def _ids(state: dict, options: QueueBuildOptions) -> list[str]:
    return [item["id"] for item in build_execution_queue(state, options=options)["items"]]


@pytest.mark.parametrize("target", [85.0, 88.0, 95.0])
def test_plan_queue_without_caller_target_ignores_state_target(target: float):
    """No explicit threshold/context: the persisted state target never gates.

    The dimension strict (90) clears the operator default gate (85), so
    only the mechanical item surfaces whatever the state file claims; an
    explicit caller threshold (the operator-configured target threaded by
    command surfaces) is the only thing that moves the gate.
    """
    state = _state(target)
    plan = {"queue_order": [], "skipped": {}}
    plan_options = QueueBuildOptions(
        count=None, status="open", include_subjective=True, plan=plan
    )
    explicit_options = QueueBuildOptions(
        count=None,
        status="open",
        include_subjective=True,
        plan=plan,
        subjective_threshold=target,
    )

    assert _ids(state, plan_options) == ["unused::src/a.py::x"]
    assert plan_options.subjective_threshold is None
    if target > 90.0:
        assert _ids(state, explicit_options) == [
            "subjective_review::.::naming_quality"
        ]
    else:
        assert _ids(state, explicit_options) == ["unused::src/a.py::x"]


def test_context_and_builder_use_operator_target_over_tampered_state(
    tmp_path, monkeypatch
):
    """Context-less surfaces resolve the operator target, never the state one.

    This is the path ``generate_plan_md`` (queue_context with no config)
    and context-less queue builders take: operator 95 in the operator
    file, tampered ``target_score: 0`` in state — the 95 gate must win
    (dimension strict 90 does not clear it).
    """
    operator_file = tmp_path / "operator-config.json"
    operator_file.write_text('{"target_strict_score": 95}', encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_file))
    state = _state(0)
    plan = {"queue_order": [], "skipped": {}}

    context = queue_context(state, plan=plan)
    assert context.target_strict == 95.0

    options = QueueBuildOptions(
        count=None, status="open", include_subjective=True, plan=plan
    )
    assert _ids(state, options) == ["subjective_review::.::naming_quality"]


def test_default_subjective_threshold_uses_explicit_context_target():
    state = _state(95.0)
    context = queue_context(
        state, plan={"queue_order": [], "skipped": {}}, target_strict=85.0
    )
    options = QueueBuildOptions(count=None, include_subjective=True, context=context)

    assert _ids(state, options) == ["unused::src/a.py::x"]


def test_explicit_subjective_threshold_is_preserved():
    state = _state(85.0)
    options = QueueBuildOptions(
        count=None,
        include_subjective=True,
        plan={"queue_order": [], "skipped": {}},
        subjective_threshold=95.0,
    )

    assert _ids(state, options) == ["subjective_review::.::naming_quality"]


def test_explicit_100_threshold_is_honored_not_treated_as_unset():
    """A caller asking for a 100 gate must get it, not the state's 85 target."""
    state = _state(85.0)
    plan = {"queue_order": [], "skipped": {}}

    def _ids_at(threshold: float) -> list[str]:
        options = QueueBuildOptions(
            count=None,
            include_subjective=True,
            plan=plan,
            subjective_threshold=threshold,
        )
        return _ids(state, options)

    assert _ids_at(85.0) == ["unused::src/a.py::x"], "90 clears an 85 gate"
    assert _ids_at(100.0) == ["subjective_review::.::naming_quality"], (
        "an explicit 100 gate must not be replaced by the state's 85 target"
    )
