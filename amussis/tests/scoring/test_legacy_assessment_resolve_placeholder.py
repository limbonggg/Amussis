"""P3 — a corrupt legacy assessment must be marked placeholder, not measured 0.

``_mark_stale_assessments_on_review_resolve`` migrates a legacy non-dict
``subjective_assessments`` entry when a review issue resolves.  The old code
wrote ``coerce_assessment_score(payload) or 0.0``: an unreadable payload and a
genuine zero produced byte-identical measured-0.0 assessments, with no
``placeholder`` marker — a corrupt value became a live 0% verdict.  These
tests pin the persisted-input rule (``coerce_percent``): a readable score is
the measurement it spells, anything else is corrupt and reads unmeasured.
"""

from __future__ import annotations

import pytest

from amussis.engine._scoring.subjective.core import append_subjective_dimensions
from amussis.engine.contracts.issues import make_issue
from amussis.engine._state.resolution import resolve_issues
from amussis.engine._state.schema import empty_state


def _resolve_with_assessment(payload: object, *, status: str = "fixed") -> dict:
    """Resolve one review issue against a state with a legacy assessment."""
    state = empty_state()
    issue = make_issue(
        "review",
        "pkg/a.py",
        "naming",
        tier=3,
        confidence="high",
        summary="naming issue",
        detail={"dimension": "naming_quality"},
    )
    state["subjective_assessments"] = {"naming_quality": payload}
    unused = make_issue(
        "unused",
        "pkg/b.py",
        "helper",
        tier=2,
        confidence="high",
        summary="unused helper",
    )
    state["work_items"] = {issue["id"]: issue, unused["id"]: unused}
    state["potentials"] = {"python": {"unused": 400}}
    resolve_issues(
        state,
        "review::",
        status=status,
        note="resolved",
        attestation="I have actually resolved this and I am not gaming the score.",
    )
    return state


def _resolve_concern_with_assessment(*, verdict: str | None) -> dict:
    """Resolve one holistic concern issue against a scored assessment."""
    state = empty_state()
    detail: dict = {"holistic": True, "dimension": "naming_quality"}
    if verdict is not None:
        detail["concern_verdict"] = verdict
    issue = make_issue(
        "concerns",
        "pkg/a.py",
        "concern::naming_quality::naming",
        tier=1,
        confidence="high",
        summary="naming concern",
        detail=detail,
    )
    state["subjective_assessments"] = {"naming_quality": {"score": 80.0}}
    state["work_items"] = {issue["id"]: issue}
    resolved = resolve_issues(
        state,
        issue["id"],
        "fixed",
        note="resolved",
        attestation="I have actually resolved this and I am not gaming the score.",
    )
    assert resolved == [issue["id"]]
    return state


def test_resolving_confirmed_import_concern_marks_assessment_stale():
    """An imported confirmed concern carries a dimension score like a review
    defect, so fixing it must stale that assessment for re-review."""
    state = _resolve_concern_with_assessment(verdict="confirmed")
    assessment = state["subjective_assessments"]["naming_quality"]
    assert assessment["score"] == 80.0
    assert assessment["needs_review_refresh"] is True
    assert assessment["refresh_reason"] == "review_issue_fixed"


def test_resolving_scan_origin_concern_does_not_mark_assessment_stale():
    """Scan-origin concern signals are not import work; resolving one must
    not stale a subjective assessment."""
    state = _resolve_concern_with_assessment(verdict=None)
    assessment = state["subjective_assessments"]["naming_quality"]
    assert "needs_review_refresh" not in assessment
    assert "refresh_reason" not in assessment


def _dimension_meta(state: dict) -> dict:
    """The subjective-assessment detector meta the scorers see downstream."""
    results: dict = {}
    append_subjective_dimensions(
        results,
        state["work_items"],
        state["subjective_assessments"],
        lambda _issue: False,
    )
    entry = next(
        entry
        for entry in results.values()
        if entry["detectors"]["subjective_assessment"]["dimension_key"]
        == "naming_quality"
    )
    return {
        "dimension_score": entry["score"],
        "placeholder": entry["detectors"]["subjective_assessment"]["placeholder"],
        "assessment_score": entry["detectors"]["subjective_assessment"][
            "assessment_score"
        ],
    }


def _recomputed_meta(state: dict) -> dict:
    """The ``dimension_scores`` row ``amussis status`` renders verbatim."""
    entry = state["dimension_scores"]["Naming quality"]
    meta = entry["detectors"]["subjective_assessment"]
    return {
        "score": entry["score"],
        "placeholder": meta["placeholder"],
        "configured_weight": meta["configured_weight"],
        "assessment_score": meta["assessment_score"],
    }

@pytest.mark.parametrize("payload", ["n/a", "", "abc", None, [85.0], True])
def test_unreadable_legacy_payload_is_marked_not_measured(payload):
    state = _resolve_with_assessment(payload)

    assessment = state["subjective_assessments"]["naming_quality"]
    assert assessment["placeholder"] is True
    assert assessment["score"] == 0.0
    assert assessment["needs_review_refresh"] is True
    assert assessment["refresh_reason"] == "review_issue_fixed"
    assert assessment["stale_since"] is not None
    assert _dimension_meta(state)["placeholder"] is True
    recomputed = _recomputed_meta(state)
    assert recomputed["placeholder"] is True
    assert recomputed["configured_weight"] == 0.0


@pytest.mark.parametrize("payload", [500, 150.5, -5, float("inf"), float("nan")])
def test_out_of_domain_legacy_payload_is_corrupt_not_clamped(payload):
    """Out of the documented 0-100 domain is corrupt input: marking it, not
    clamping it into a number that invites trust in either direction."""
    state = _resolve_with_assessment(payload)

    assessment = state["subjective_assessments"]["naming_quality"]
    assert assessment["placeholder"] is True
    assert assessment["score"] == 0.0
    assert _dimension_meta(state)["placeholder"] is True
    recomputed = _recomputed_meta(state)
    assert recomputed["placeholder"] is True
    assert recomputed["configured_weight"] == 0.0


@pytest.mark.parametrize(
    ("payload", "expected"),
    [(0.0, 0.0), (0, 0.0), ("0", 0.0), (82, 82.0), ("85", 85.0)],
)
def test_readable_legacy_payload_stays_a_measurement(payload, expected):
    """A genuine 0.0 (and any other readable score) is a measurement, never
    a placeholder — the corrupt and the zero must not collapse into one row."""
    state = _resolve_with_assessment(payload)

    assessment = state["subjective_assessments"]["naming_quality"]
    assert assessment["score"] == expected
    assert "placeholder" not in assessment
    assert assessment["needs_review_refresh"] is True
    assert assessment["refresh_reason"] == "review_issue_fixed"

    meta = _dimension_meta(state)
    assert meta["placeholder"] is False
    assert meta["assessment_score"] == expected
    assert meta["dimension_score"] == expected

    recomputed = _recomputed_meta(state)
    assert recomputed["placeholder"] is False
    assert recomputed["configured_weight"] > 0.0
    assert recomputed["score"] == expected

    corrupt = _resolve_with_assessment("n/a")
    assert (
        "placeholder" in corrupt["subjective_assessments"]["naming_quality"]
    )


def test_corrupt_and_genuine_zero_produce_distinguishable_verdicts():
    """The pair the old code made byte-identical must now differ in exactly
    the way a consumer can act on: the placeholder mark."""
    corrupt = _resolve_with_assessment("n/a")
    measured_zero = _resolve_with_assessment(0.0)

    corrupt_assessment = corrupt["subjective_assessments"]["naming_quality"]
    zero_assessment = measured_zero["subjective_assessments"]["naming_quality"]
    assert corrupt_assessment["placeholder"] is True
    assert "placeholder" not in zero_assessment
    assert corrupt_assessment["score"] == zero_assessment["score"] == 0.0

    assert _dimension_meta(corrupt)["placeholder"] is True
    assert _dimension_meta(measured_zero)["placeholder"] is False
    assert _recomputed_meta(corrupt)["placeholder"] is True
    assert _recomputed_meta(measured_zero)["placeholder"] is False
    assert _recomputed_meta(measured_zero)["configured_weight"] > 0.0


def test_wontfix_resolution_marks_corrupt_payload_the_same_way():
    """The placeholder rule is about the payload, not the resolution status."""
    state = _resolve_with_assessment(None, status="wontfix")

    assessment = state["subjective_assessments"]["naming_quality"]
    assert assessment["placeholder"] is True
    assert assessment["refresh_reason"] == "review_issue_wontfix"
