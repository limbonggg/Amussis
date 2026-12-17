"""Certification gate engine semantics: recompute, evidence, and provenance."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from amussis.engine._scoring import certification as certification_mod
from amussis.engine._scoring.certification_evidence import (
    CERTIFICATION_BLOCKER_ORDER,
    certification_blocker_remedy,
)
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine.contracts.review_dimensions.metadata import default_dimension_keys
from amussis.engine.state_api import evaluate_certification
from amussis.state_io import empty_state

_TS = "2026-01-01T00:00:00+00:00"
_IMPORT_TS = "2026-01-01T00:00:02+00:00"


def _issue(detector: str = "unused", idx: int = 0) -> dict[str, Any]:
    return {
        "id": f"{detector}-{idx}",
        "detector": detector,
        "file": f"src/a{idx}.py",
        "status": "open",
        "confidence": "high",
        "tier": 3,
        "summary": "x",
        "zone": "production",
    }


def _clean_state(
    *,
    potentials: dict[str, int] | None = None,
    declared: frozenset[str] = frozenset({"unused"}),
    issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state = empty_state()
    merge_scan(
        state,
        issues or [],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials=potentials or {"unused": 10},
            declared_detectors=declared,
        ),
    )
    return state


def _verified_state(
    *,
    mode: str = "trusted_internal",
    import_id: str | None = "imp-1",
    assessed_at: str = _TS,
    extra: dict[str, Any] | None = None,
    issues: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    state = _clean_state(issues=issues)
    dims = sorted(default_dimension_keys())
    store: dict[str, Any] = {}
    for dim in dims:
        payload: dict[str, Any] = {
            "score": 95.0,
            "source": "review",
            "assessed_at": assessed_at,
        }
        if import_id is not None:
            payload["assessment_import_id"] = import_id
        payload.update(extra or {})
        store[dim] = payload
    state["subjective_assessments"] = store
    entry: dict[str, Any] = {
        "timestamp": _IMPORT_TS,
        "mode": mode,
        "assessment_timestamps": {dim: assessed_at for dim in dims},
    }
    if import_id is not None:
        entry["assessment_import_id"] = import_id
    state["assessment_import_audit"] = [entry]
    return state


def _codes(blockers: list[dict[str, Any]]) -> list[str]:
    return [str(item["code"]) for item in blockers]


def test_mechanical_only_never_claims_certified_even_with_complete_review() -> None:
    state = _verified_state(mode="trusted_internal")
    evaluation = evaluate_certification(state, policy="mechanical-only")
    assert evaluation.strict_target["met"] is True
    assert evaluation.strict_target["certified"] is False
    assert evaluation.certification["status"] == "mechanical-only"
    assert evaluation.certification["certified"] is False
    assert evaluation.certification["blockers"] == []
    assert evaluation.certification["advisory"] == []
    assert [item["code"] for item in evaluation.certification["blockers"]] == []


def test_complete_verified_evidence_below_target_is_not_certified() -> None:
    state = _verified_state(mode="trusted_internal", issues=[_issue()])
    evaluation = evaluate_certification(state, target_strict_score=100.0)
    assert evaluation.strict_target["current"] is not None
    assert evaluation.strict_target["current"] < 100.0
    assert evaluation.strict_target["met"] is False
    assert evaluation.strict_target["certified"] is False
    assert evaluation.certification["certified"] is False
    assert evaluation.certification["status"] == "uncertified"
    assert "target_not_met" in _codes(evaluation.strict_target["blockers"])


def test_clean_repo_fails_certified_but_mechanical_only_meets_target() -> None:
    state = _clean_state()
    certified = evaluate_certification(state)
    assert certified.strict_target["current"] == 100.0
    assert certified.strict_target["met"] is False
    assert certified.certification["certified"] is False
    assert certified.certification["status"] == "uncertified"
    missing = certified.certification["blockers"][0]
    assert missing["code"] == "subjective_review_missing"
    assert missing["details"]["count"] == 20
    assert missing["details"]["expected"] == 20

    mechanical = evaluate_certification(state, policy="mechanical-only")
    assert mechanical.strict_target["met"] is True
    assert mechanical.certification["certified"] is False
    assert mechanical.certification["status"] == "mechanical-only"
    assert mechanical.certification["blockers"] == []
    assert _codes(mechanical.certification["advisory"]) == [
        "subjective_review_missing"
    ]


def test_stored_strict_score_is_not_trusted_and_original_is_not_mutated() -> None:
    state = _clean_state(issues=[_issue()])
    recomputed = copy.deepcopy(state)
    from amussis.engine._scoring.state_integration import recompute_stats

    recompute_stats(recomputed)
    actual_strict = float(recomputed["strict_score"])
    assert actual_strict < 95.0

    state["strict_score"] = 100.0
    state["objective_score"] = 100.0
    state["overall_score"] = 100.0
    state["verified_strict_score"] = 100.0
    state["dimension_scores"]["Code quality"]["score"] = 100.0
    state["dimension_scores"]["Code quality"]["strict"] = 100.0
    before = copy.deepcopy(state)

    evaluation = evaluate_certification(
        state,
        policy="mechanical-only",
        target_strict_score=95.0,
    )
    assert evaluation.recomputed is True
    assert evaluation.scores["strict"] == actual_strict
    assert evaluation.strict_target["met"] is False
    assert "target_not_met" in _codes(evaluation.strict_target["blockers"])
    assert state == before


def test_recompute_failure_never_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise ValueError("corrupt denominators")

    monkeypatch.setattr(certification_mod, "recompute_stats", _boom)
    state = _clean_state()
    evaluation = evaluate_certification(state, policy="mechanical-only")
    assert evaluation.recomputed is False
    assert evaluation.strict_target["met"] is False
    assert evaluation.certification["certified"] is False
    assert _codes(evaluation.strict_target["blockers"])[0] == "recompute_failed"


def test_legacy_no_measured_evidence_keeps_display_scores_but_blocks() -> None:
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {"scan_count": 1, "last_scan": _TS, "scan_path": "."},
    }
    state["potentials"] = {"python": {"unused": 10}}
    state["overall_score"] = 80.0
    state["objective_score"] = 80.0
    state["strict_score"] = 70.0
    state["verified_strict_score"] = 70.0
    before = copy.deepcopy(state)

    evaluation = evaluate_certification(state, target_strict_score=50.0)
    assert evaluation.scores["strict"] == 70.0
    assert evaluation.strict_target["current"] == 70.0
    assert evaluation.strict_target["met"] is False
    assert evaluation.certification["certified"] is False
    assert "no_measured_evidence" in _codes(evaluation.certification["blockers"])
    assert state == before


def test_verified_provenance_certifies_but_operator_and_raw_attest_do_not() -> None:
    for mode in ("trusted_internal", "attested_external"):
        evaluation = evaluate_certification(_verified_state(mode=mode))
        assert evaluation.certification["certified"] is True
        assert evaluation.certification["status"] == "certified"
        assert evaluation.certification["blockers"] == []
        assert evaluation.strict_target["met"] is True

    operator = evaluate_certification(_verified_state(mode="operator_attested"))
    assert operator.certification["certified"] is False
    assert _codes(operator.certification["blockers"]) == [
        "subjective_review_unverified"
    ]
    assert (
        operator.certification["blockers"][0]["details"]["provenance"][
            sorted(default_dimension_keys())[0]
        ]
        == "operator_attested_unverified"
    )

    raw_attest = _verified_state(mode="trusted_internal", import_id=None)
    raw_attest["assessment_import_audit"] = []
    for payload in raw_attest["subjective_assessments"].values():
        payload.pop("assessment_import_id", None)
        payload["attestation"] = "x"
    evaluation = evaluate_certification(raw_attest)
    assert evaluation.certification["certified"] is False
    assert "subjective_review_unverified" in _codes(
        evaluation.certification["blockers"]
    )


def test_manual_override_audit_entry_marks_provisional_without_payload_flag() -> None:
    state = _verified_state(mode="trusted_internal")
    dim = sorted(default_dimension_keys())[0]
    new_ts = "2026-01-02T00:00:00+00:00"
    state["subjective_assessments"][dim]["assessed_at"] = new_ts
    state["assessment_import_audit"].append(
        {
            "timestamp": new_ts,
            "mode": "manual_override",
            "provisional": True,
            "override_used": True,
            "assessment_timestamps": {dim: new_ts},
        }
    )
    evaluation = evaluate_certification(state)
    codes = _codes(evaluation.certification["blockers"])
    assert "subjective_review_provisional" in codes
    assert evaluation.certification["certified"] is False


def test_latest_audit_wins_over_stale_payload_import_id() -> None:
    state = _verified_state(mode="trusted_internal")
    dims = sorted(default_dimension_keys())
    new_ts = "2026-01-02T00:00:00+00:00"
    dim = dims[0]
    state["subjective_assessments"][dim].update(
        {
            "assessed_at": new_ts,
            "source": "manual_override",
            "provisional_override": True,
        }
    )
    state["assessment_import_audit"].append(
        {
            "timestamp": new_ts,
            "mode": "manual_override",
            "assessment_timestamps": {dim: new_ts},
        }
    )
    evaluation = evaluate_certification(state)
    codes = _codes(evaluation.certification["blockers"])
    assert "subjective_review_unverified" in codes
    assert "subjective_review_provisional" in codes
    assert evaluation.certification["certified"] is False


def test_provisional_and_stale_blockers_with_verified_provenance() -> None:
    provisional = _verified_state(extra={"provisional_override": True})
    codes = _codes(evaluate_certification(provisional).certification["blockers"])
    assert codes == ["subjective_review_provisional"]

    stale = _verified_state(extra={"needs_review_refresh": True})
    codes = _codes(evaluate_certification(stale).certification["blockers"])
    assert codes == ["subjective_review_stale"]


def test_mechanical_blockers_and_deterministic_order() -> None:
    state = _clean_state(
        declared=frozenset({"unused", "smells"}),
        issues=[_issue("smells")],
    )
    state["scan_coverage"] = {
        "python": {
            "status": "reduced",
            "confidence": 0.5,
            "detectors": {
                "unused": {"status": "reduced", "confidence": 0.5},
            },
        }
    }
    evaluation = evaluate_certification(state, policy="mechanical-only")
    codes = _codes(evaluation.certification["blockers"])
    assert {
        "coverage_incomplete",
        "coverage_reduced",
        "score_confidence_reduced",
        "scoring_degraded",
        "partial_scope",
    } <= set(codes)
    order = {code: index for index, code in enumerate(CERTIFICATION_BLOCKER_ORDER)}
    assert [order[code] for code in codes] == sorted(order[code] for code in codes)


def test_partial_scope_and_incomplete_detector_blockers() -> None:
    state = _clean_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            scan_path="src/sub",
            potentials={"dupes": 10},
        ),
    )
    evaluation = evaluate_certification(state, policy="mechanical-only")
    codes = _codes(evaluation.certification["blockers"])
    assert "partial_scope" in codes
    assert "incomplete_detector_evidence" in codes


def test_prior_scan_dimension_row_cannot_certify() -> None:
    state = _clean_state(issues=[_issue()])
    baseline = evaluate_certification(
        state, policy="mechanical-only", target_strict_score=95.0
    )
    state["dimension_scores"]["Security"] = {
        "score": 100.0,
        "strict": 100.0,
        "verified_strict_score": 100.0,
        "checks": 1_000_000,
        "failing": 0,
        "strict_failing": 0,
        "tier": 1,
        "detectors": {"bandit": {"potential": 1_000_000, "failing": 0}},
        "strict_detectors": {"bandit": {"potential": 1_000_000, "failing": 0}},
    }

    evaluation = evaluate_certification(
        state, policy="mechanical-only", target_strict_score=95.0
    )

    assert evaluation.recomputed is True
    assert evaluation.scores["strict"] == baseline.scores["strict"]
    assert evaluation.strict_target["met"] is False
    assert "target_not_met" in _codes(evaluation.strict_target["blockers"])


def test_zero_check_scan_with_stored_aggregates_is_unavailable() -> None:
    state = _clean_state(potentials={"unused": 0})
    for stored_key in (
        "overall_score",
        "objective_score",
        "strict_score",
        "verified_strict_score",
    ):
        state[stored_key] = 100.0

    evaluation = evaluate_certification(
        state, policy="mechanical-only", target_strict_score=0.0
    )

    assert evaluation.recomputed is True
    assert evaluation.scores == {
        "overall": None,
        "objective": None,
        "strict": None,
        "verified": None,
    }
    assert evaluation.strict_target["met"] is False
    assert _codes(evaluation.strict_target["blockers"]) == ["score_unavailable"]


def test_language_without_declared_detectors_is_unknown_coverage() -> None:
    state = _clean_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="rust",
            scan_path=".",
            potentials={"unused": 5},
            declared_detectors=frozenset(),
        ),
    )

    evaluation = evaluate_certification(state, policy="mechanical-only")

    blockers = {blocker["code"]: blocker for blocker in evaluation.certification["blockers"]}
    assert blockers["coverage_unknown"]["details"] == {"languages": ["rust"]}
    assert evaluation.strict_target["met"] is False


def test_open_work_item_blocks_certified_but_not_mechanical_only() -> None:
    state = _verified_state(issues=[_issue()])
    before = copy.deepcopy(state)

    certified = evaluate_certification(state)
    assert certified.strict_target["met"] is False
    assert certified.strict_target["certified"] is False
    assert certified.certification["status"] == "uncertified"
    assert certified.certification["certified"] is False
    assert _codes(certified.certification["blockers"]) == ["queue_not_drained"]
    blocker = certified.certification["blockers"][0]
    assert blocker["details"]["count"] == 1
    assert blocker["details"]["sample_ids"] == ["unused-0"]
    assert "amussis next" in certification_blocker_remedy("queue_not_drained")
    assert state == before

    mechanical = evaluate_certification(state, policy="mechanical-only")
    assert mechanical.strict_target["met"] is True
    assert mechanical.certification["status"] == "mechanical-only"
    assert mechanical.certification["certified"] is False
    assert mechanical.certification["blockers"] == []
    assert mechanical.certification["advisory"] == []
    assert state == before


def test_marking_open_item_fixed_restores_certification() -> None:
    state = _verified_state(issues=[_issue()])
    assert evaluate_certification(state).certification["certified"] is False

    state["work_items"]["unused-0"]["status"] = "fixed"
    evaluation = evaluate_certification(state)

    assert evaluation.certification["certified"] is True
    assert evaluation.certification["status"] == "certified"
    assert evaluation.certification["blockers"] == []
    assert evaluation.strict_target["met"] is True


@pytest.mark.parametrize(
    "status",
    [
        "fixed",
        "wontfix",
        "deferred",
        "false_positive",
        "triaged_out",
        "quarantined",
        "Open",
    ],
)
def test_non_open_work_item_status_does_not_block_certification(
    status: str,
) -> None:
    state = _verified_state(issues=[_issue()])
    state["work_items"]["unused-0"]["status"] = status

    evaluation = evaluate_certification(state)

    assert evaluation.certification["certified"] is True
    assert evaluation.strict_target["met"] is True
    assert evaluation.certification["blockers"] == []


def test_queue_not_drained_orders_before_target_not_met() -> None:
    state = _verified_state(issues=[_issue()])

    evaluation = evaluate_certification(state, target_strict_score=100.0)

    assert _codes(evaluation.certification["blockers"]) == [
        "queue_not_drained",
        "target_not_met",
    ]
    assert CERTIFICATION_BLOCKER_ORDER.index("queue_not_drained") < (
        CERTIFICATION_BLOCKER_ORDER.index("target_not_met")
    )


def test_queue_blocker_samples_ids_and_reads_legacy_issues_fallback() -> None:
    many = _verified_state(issues=[_issue("review", idx=i) for i in range(12)])
    blocker = next(
        item
        for item in evaluate_certification(many).certification["blockers"]
        if item["code"] == "queue_not_drained"
    )
    assert blocker["details"]["count"] == 12
    assert blocker["details"]["sample_ids"] == sorted(
        f"review-{i}" for i in range(12)
    )[:10]

    legacy = _verified_state(issues=[_issue()])
    legacy["issues"] = legacy.pop("work_items")
    evaluation = evaluate_certification(legacy)
    assert _codes(evaluation.certification["blockers"]) == ["queue_not_drained"]


def test_queue_blocker_reads_original_state_not_recomputed_working_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_recompute = certification_mod.recompute_stats

    def _drain_working(working: Any, **kwargs: Any) -> None:
        working["work_items"] = {}
        working.pop("issues", None)
        original_recompute(working, **kwargs)

    monkeypatch.setattr(certification_mod, "recompute_stats", _drain_working)
    drained_in_working = evaluate_certification(_verified_state(issues=[_issue()]))
    assert _codes(drained_in_working.certification["blockers"]) == [
        "queue_not_drained"
    ]
    assert drained_in_working.state["work_items"] == {}

    def _add_open_working(working: Any, **kwargs: Any) -> None:
        original_recompute(working, **kwargs)
        working["work_items"] = {
            "sneaky-open": {"id": "sneaky-open", "status": "open"}
        }

    monkeypatch.setattr(certification_mod, "recompute_stats", _add_open_working)
    added_in_working = evaluate_certification(_verified_state())
    assert added_in_working.certification["certified"] is True
    assert added_in_working.certification["blockers"] == []
    assert "sneaky-open" in added_in_working.state["work_items"]
