"""Subjective scoring and display-name regression tests for scoring."""

from __future__ import annotations

import pytest

from amussis.engine._scoring.policy.core import (
    CONFIDENCE_WEIGHTS,
    DIMENSIONS,
    MIN_SAMPLE,
    SUBJECTIVE_CHECKS,
    TIER_WEIGHTS,
)
from amussis.engine._scoring.results.core import (
    compute_dimension_scores,
    compute_health_breakdown,
    compute_health_score,
    compute_score_impact,
)
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES


def _issue(
    detector: str,
    *,
    status: str = "open",
    confidence: str = "high",
    file: str = "a.py",
    zone: str = "production",
) -> dict:
    """Build a minimal issue dict."""
    return {
        "detector": detector,
        "status": status,
        "confidence": confidence,
        "file": file,
        "zone": zone,
    }


def _issues_dict(*issues: dict) -> dict:
    """Wrap a list of issue dicts into an id-keyed dict."""
    return {str(i): f for i, f in enumerate(issues)}


class TestSubjectiveScoring:
    """Tests for the subjective_assessments kwarg on compute_dimension_scores."""

    def test_no_assessments_no_change(self):
        """Calling with subjective_assessments=None produces the same result as before."""
        potentials = {"unused": 100}
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
        )
        without = compute_dimension_scores(issues, potentials)
        with_none = compute_dimension_scores(
            issues, potentials, subjective_assessments=None
        )
        assert without == with_none

    def test_single_assessment_dimension(self):
        """One assessment adds a dimension with the right shape."""
        assessments = {"naming_quality": {"score": 75}}
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        assert "Naming quality" in result
        dim = result["Naming quality"]
        assert dim["score"] == 75.0
        assert dim["tier"] == 4
        assert dim["checks"] == SUBJECTIVE_CHECKS
        assert dim["failing"] == 0
        assert "subjective_assessment" in dim["detectors"]
        det = dim["detectors"]["subjective_assessment"]
        assert det["potential"] == SUBJECTIVE_CHECKS
        assert det["pass_rate"] == 0.75
        assert det["weighted_failures"] == pytest.approx(2.5)
        assert det["assessment_score"] == 75.0

    def test_allowed_subjective_dimensions_scopes_defaults_not_assessments(self):
        """allowed_subjective_dimensions gates which defaults get 0-score
        placeholders but explicit assessments always count — they were
        deliberately imported and should not be silently discarded."""
        assessments = {
            "naming_quality": {"score": 75},
            "custom_domain_fit": {"score": 60},
        }
        result = compute_dimension_scores(
            {},
            {},
            subjective_assessments=assessments,
            allowed_subjective_dimensions={"naming_quality"},
        )
        assert "Naming quality" in result
        assert "Custom Domain Fit" in result
        assert result["Custom Domain Fit"]["score"] == 60.0

    def test_scoring_allowed_subjective_uses_full_scorecard(self):
        """Scoring keeps every imported assessment, not only the curated subset.

        The full scorecard (``load_dimensions_for_lang``) must stay a superset
        of the curated per-language review subset
        (``HOLISTIC_DIMENSIONS_BY_LANG``), and scoring must not filter an
        imported assessment against either list: the subjective pool is
        exactly the assessed dimensions (M10).
        """
        from amussis.engine._scoring.state_integration import recompute_stats
        from amussis.engine._state.schema import empty_state
        from amussis.intelligence.review.dimensions.data import (
            load_dimensions_for_lang,
        )
        from amussis.intelligence.review.dimensions.lang import (
            HOLISTIC_DIMENSIONS_BY_LANG,
        )

        for lang_name, curated in HOLISTIC_DIMENSIONS_BY_LANG.items():
            full_dims, _, _ = load_dimensions_for_lang(lang_name)
            missing = set(curated) - set(full_dims)
            assert not missing, (
                f"{lang_name}: curated dims {missing} not in full scorecard"
            )
            assert len(full_dims) > len(curated), (
                f"{lang_name}: full scorecard ({len(full_dims)}) should be "
                f"larger than curated subset ({len(curated)})"
            )

        full_dims, _, _ = load_dimensions_for_lang("python")
        curated = set(HOLISTIC_DIMENSIONS_BY_LANG["python"])
        outside_curated = sorted(set(full_dims) - curated)
        assert outside_curated
        dimension = outside_curated[0]

        state = empty_state()
        state["potentials"] = {"python": {"dupes": 10}}
        state["subjective_assessments"] = {dimension: {"score": 70}}
        recompute_stats(state)

        scored = {
            data["detectors"]["subjective_assessment"]["dimension_key"]
            for data in state["dimension_scores"].values()
            if "subjective_assessment" in data.get("detectors", {})
            and not data["detectors"]["subjective_assessment"].get("placeholder")
        }
        assert scored == {dimension}

    def test_multiple_assessment_dimensions(self):
        """Two assessments show up independently."""
        assessments = {
            "naming_quality": {"score": 80},
            "error_handling": {"score": 60},
        }
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        assert "Naming quality" in result
        assert "Error Handling" in result
        assert result["Naming quality"]["score"] == 80.0
        assert result["Error Handling"]["score"] == 60.0

    def test_assessment_perfect_score(self):
        """score=100 yields pass_rate=1.0 and weighted_failures=0."""
        assessments = {"perfection": {"score": 100}}
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        det = result["Perfection"]["detectors"]["subjective_assessment"]
        assert det["pass_rate"] == 1.0
        assert det["weighted_failures"] == 0.0

    def test_assessment_zero_score(self):
        """Zero assessment score yields zero dimension score."""
        assessments = {"disaster": {"score": 0}}
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        dim = result["Disaster"]
        assert dim["score"] == 0.0
        det = dim["detectors"]["subjective_assessment"]
        assert det["pass_rate"] == 0.0
        assert det["weighted_failures"] == pytest.approx(SUBJECTIVE_CHECKS)
        assert det["assessment_score"] == 0.0

    def test_scan_reset_subjective_forces_zero_until_rereview(self):
        assessments = {
            "naming_quality": {
                "score": 0,
                "source": "scan_reset_subjective",
                "reset_by": "scan_reset_subjective",
                "placeholder": True,
            }
        }
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        dim = result["Naming quality"]
        assert dim["score"] == 0.0
        det = dim["detectors"]["subjective_assessment"]
        assert det["pass_rate"] == 0.0
        assert det["placeholder"] is True

    @pytest.mark.parametrize(
        "payload",
        [
            {"score": "n/a"},
            {"score": "eighty"},
            {"score": None},
            {"score": True},
            {"score": False},
            {"score": {}},
            {"score": []},
            {},
            {"score": float("nan")},
            {"score": float("inf")},
            {"score": 150},
            {"score": -10},
        ],
    )
    def test_unreadable_assessment_score_is_a_placeholder_not_a_measured_zero(
        self, payload
    ):
        """A corrupt verdict is unmeasured, never a measured zero.

        A persisted assessment whose ``score`` cannot be read as a 0-100
        number carries no verdict at all. Scoring it 0.0 charged one corrupt
        file up to the full subjective fraction of the headline (75 points)
        for a judgment nobody made, and the row was indistinguishable from
        an honest measured zero. It now reads as a placeholder — the same
        encoding as "no assessment" — so ``state_integration`` zeroes its
        weight and the subjective pool renormalizes over real verdicts. A
        readable ``0`` stays a measured zero (see ``test_assessment_zero_score``).
        """
        result = compute_dimension_scores(
            {}, {}, subjective_assessments={"naming_quality": payload}
        )
        dim = result["Naming quality"]
        assert dim["score"] == 0.0
        det = dim["detectors"]["subjective_assessment"]
        assert det["placeholder"] is True, payload
        assert det["pass_rate"] == 0.0
        assert det["assessment_score"] == 0.0

    def test_corrupt_assessment_does_not_drag_the_headline_like_a_zero(self):
        """One corrupt file must not cost the subjective share.

        With perfect mechanical coverage, a measured-zero verdict on the
        weight-2 naming dimension costs only its D-C coverage-scaled share
        (2/123 of the 75% budget, 100 -> 98.8), while a corrupt assessment —
        unmeasured — leaves the headline at the mechanical score, exactly
        as having no assessment does.
        """
        from amussis.engine._scoring.state_integration import recompute_stats
        from amussis.engine._state.schema import empty_state

        def headline(assessments: dict | None) -> float:
            state = empty_state()
            state["potentials"] = {"python": {"unused": 100}}
            if assessments is not None:
                state["subjective_assessments"] = assessments
            recompute_stats(state)
            return state["overall_score"]

        assert headline({"naming_quality": {"score": 0}}) == 98.8
        assert headline({"naming_quality": {"score": "n/a"}}) == 100.0
        assert headline({"naming_quality": {"score": "n/a"}}) == headline(None)
        assert headline({"naming_quality": {"score": 80}}) == 99.8

    @pytest.mark.parametrize(
        "payload",
        [
            {"score": "n/a"},
            {"score": None},
            {"score": 150},
            {},
        ],
    )
    def test_corrupt_assessment_retracts_the_prior_row_when_nothing_is_measured(
        self, payload
    ):
        """The nothing-measured branch must not republish a corrupt verdict.

        ``_publish_nothing_measured`` republishes prior subjective rows
        whose raw assessment payload still holds a measurement
        (``_measured_subjective_dimensions``) and drops the ones whose
        payload is a placeholder (``_drop_unmeasured_subjective_dimensions``).
        Both readers key on ``_placeholder_assessment`` over the raw
        payload, so a corrupt ``{"score": "n/a"}`` — neither a measurement
        nor an explicit placeholder flag — used to slip past both: the
        drop kept the row and the republish carried its stale 80.0 at full
        weight, even though the bundle path already scored the same payload
        as a zero-weight placeholder. The corrupt payload now counts as a
        placeholder everywhere, so the prior row is retracted and the
        headline falls back to the never-measured 100. A readable ``0``
        and a valid verdict still republish.
        """
        from amussis.engine._scoring.state_integration import recompute_stats
        from amussis.engine._state.schema import empty_state

        def prior_state(assessment: dict) -> dict:
            state = empty_state()
            state["dimension_scores"] = {
                "Naming quality": {
                    "score": 80.0,
                    "strict": 80.0,
                    "verified_strict_score": 80.0,
                    "checks": SUBJECTIVE_CHECKS,
                    "failing": 0,
                    "tier": 4,
                    "detectors": {
                        "subjective_assessment": {
                            "potential": SUBJECTIVE_CHECKS,
                            "pass_rate": 0.8,
                            "failing": 0,
                            "weighted_failures": 2.0,
                            "assessment_score": 80.0,
                            "placeholder": False,
                            "dimension_key": "naming_quality",
                            "configured_weight": 2.0,
                        }
                    },
                }
            }
            state["subjective_assessments"] = {"naming_quality": assessment}
            state["potentials"] = {}
            return state

        corrupt = prior_state(payload)
        recompute_stats(corrupt)
        assert "Naming quality" not in corrupt["dimension_scores"]
        assert corrupt["overall_score"] == 100.0
        assert corrupt["verified_strict_score"] == 100.0

        measured_zero = prior_state({"score": 0})
        recompute_stats(measured_zero)
        assert "Naming quality" in measured_zero["dimension_scores"]
        assert measured_zero["overall_score"] == 80.0

        valid = prior_state({"score": 80})
        recompute_stats(valid)
        assert "Naming quality" in valid["dimension_scores"]
        assert valid["overall_score"] == 80.0
        assert valid["dimension_scores"]["Naming quality"]["score"] == 80.0

    def test_assessment_score_outside_domain_reads_as_zero(self):
        """Scores outside 0-100 are *absent*, not clamped.

        Clamping ``150`` to ``100.0`` awarded a perfect score for a number the
        assessment cannot mean — and a perfect score is the one nobody
        investigates. ``NaN``/``inf`` reached the same clamp and became a
        perfect 100.0 as well. Out-of-domain now reads 0.0, the same direction
        every other degraded score takes, so it over-flags instead of silently
        granting full marks.
        """
        assessments = {
            "too_high": {"score": 150},
            "too_low": {"score": -10},
            "not_a_number": {"score": float("nan")},
            "infinite": {"score": float("inf")},
        }
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        for name in ("Too High", "Too Low", "Not A Number", "Infinite"):
            assert result[name]["score"] == 0.0, name
            det = result[name]["detectors"]["subjective_assessment"]
            assert det["pass_rate"] == 0.0, name
            assert det["assessment_score"] == 0.0, name

    def test_assessment_in_objective_score(self):
        """Subjective dimensions feed into compute_health_score correctly."""
        assessments = {"naming_quality": {"score": 50}}
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        score = compute_health_score(result)
        breakdown = compute_health_breakdown(result)
        assert breakdown["subjective_avg"] is not None
        assert score == pytest.approx(float(breakdown["subjective_avg"]), abs=0.2)

    def test_assessment_budget_blend(self):
        """Subjective dimensions use budget blend, not sample dampening.

        The overall score blends mechanical and subjective pool averages
        at the configured SUBJECTIVE_WEIGHT_FRACTION ratio,
        regardless of how many subjective dimensions there are.
        """
        from amussis.engine._scoring.policy.core import SUBJECTIVE_WEIGHT_FRACTION

        potentials = {"unused": MIN_SAMPLE}
        from amussis.intelligence.review import DIMENSIONS as REVIEW_DIMS

        assessments = {d: {"score": 0} for d in REVIEW_DIMS}
        result = compute_dimension_scores(
            {}, potentials, subjective_assessments=assessments
        )

        score = compute_health_score(result)
        expected = 100.0 * (1 - SUBJECTIVE_WEIGHT_FRACTION) + 0.0 * SUBJECTIVE_WEIGHT_FRACTION
        assert score == pytest.approx(round(expected, 1), abs=0.2)

    def test_assessment_counts_open_review_issues(self):
        """Open review issues are tracked but don't drive the score."""
        f1 = _issue("review", status="open", file="a.py")
        f1["detail"] = {"dimension": "naming_quality"}
        f2 = _issue("review", status="open", file="b.py")
        f2["detail"] = {"dimension": "naming_quality"}
        f3 = _issue("review", status="resolved", file="c.py")
        f3["detail"] = {"dimension": "naming_quality"}
        issues = _issues_dict(f1, f2, f3)
        assessments = {"naming_quality": {"score": 70}}
        result = compute_dimension_scores(
            issues, {}, subjective_assessments=assessments
        )
        dim = result["Naming quality"]
        assert dim["failing"] == 2
        det = dim["detectors"]["subjective_assessment"]
        assert det["failing"] == 2
        assert det["pass_rate"] == 0.7
        assert dim["score"] == 70.0

    def test_assessment_ignores_review_issue_with_detail_none(self):
        f1 = _issue("review", status="open", file="a.py")
        f1["detail"] = None
        f2 = _issue("review", status="open", file="b.py")
        f2["detail"] = {"dimension": "naming_quality"}
        issues = _issues_dict(f1, f2)
        assessments = {"naming_quality": {"score": 70}}

        result = compute_dimension_scores(issues, {}, subjective_assessments=assessments)

        dim = result["Naming quality"]
        det = dim["detectors"]["subjective_assessment"]
        assert dim["failing"] == 1
        assert det["failing"] == 1
        assert dim["score"] == 70.0

    def test_assessment_component_breakdown_propagates_to_detector_metadata(self):
        assessments = {
            "abstraction_fitness": {
                "score": 78,
                "components": [
                    "Abstraction Leverage",
                    "Indirection Cost",
                    "Interface Honesty",
                ],
                "component_scores": {
                    "Abstraction Leverage": 81,
                    "Indirection Cost": 72,
                    "Interface Honesty": 83,
                },
            }
        }
        result = compute_dimension_scores({}, {}, subjective_assessments=assessments)
        det = result["Abstraction fit"]["detectors"]["subjective_assessment"]
        assert det["components"] == [
            "Abstraction Leverage",
            "Indirection Cost",
            "Interface Honesty",
        ]
        assert det["component_scores"]["Abstraction Leverage"] == 81.0
        assert det["component_scores"]["Indirection Cost"] == 72.0
        assert det["component_scores"]["Interface Honesty"] == 83.0

    def test_assessment_ignores_non_review_issues(self):
        """Smells issues with a dimension field do not count as assessment issues."""
        f = _issue("smells", status="open", file="a.py")
        f["detail"] = {"dimension": "naming_quality"}
        issues = _issues_dict(f)
        assessments = {"naming_quality": {"score": 80}}
        result = compute_dimension_scores(
            issues, {}, subjective_assessments=assessments
        )
        dim = result["Naming quality"]
        assert dim["failing"] == 0

    def test_compute_score_impact_returns_zero_for_subjective(self):
        """compute_score_impact returns 0.0 for subjective dimensions."""
        assessments = {"naming_quality": {"score": 50}}
        dim_scores = compute_dimension_scores(
            {}, {}, subjective_assessments=assessments
        )
        potentials = {}
        impact = compute_score_impact(
            dim_scores, potentials, "subjective_assessment", 5
        )
        assert impact == 0.0

    def test_subjective_review_not_in_any_scoring_dimension(self):
        """Verify subjective_review is excluded from scoring dimensions (non-objective)."""
        from amussis.engine._scoring.policy.core import _NON_OBJECTIVE_DETECTORS
        assert "subjective_review" in _NON_OBJECTIVE_DETECTORS
        for dim in DIMENSIONS:
            assert "subjective_review" not in dim.detectors, (
                f"subjective_review should not be in {dim.name}"
            )


class TestConstants:
    def test_confidence_weights_keys(self):
        assert set(CONFIDENCE_WEIGHTS.keys()) == {"high", "medium", "low"}

    def test_tier_weights_keys(self):
        assert set(TIER_WEIGHTS.keys()) == {1, 2, 3, 4}

    def test_all_dimensions_have_detectors(self):
        for dim in DIMENSIONS:
            assert len(dim.detectors) > 0, f"{dim.name} has no detectors"

    def test_no_duplicate_detectors_across_dimensions(self):
        seen = set()
        for dim in DIMENSIONS:
            for det in dim.detectors:
                assert det not in seen, f"Detector {det} appears in multiple dimensions"
                seen.add(det)


class TestSubjectiveDimensionCollision:
    """Ensure subjective dimensions don't overwrite mechanical dimensions."""

    def test_security_collision_suffixed(self):
        """Subjective 'security' → 'Security' collides with
        mechanical 'Security'. Should be suffixed with (subjective)."""
        issues = _issues_dict(
            _issue("security", status="open", confidence="high"),
        )
        potentials = {"security": 10}
        assessments = {"security": {"score": 60}}
        result = compute_dimension_scores(
            issues, potentials, subjective_assessments=assessments
        )
        assert "Security" in result
        assert "Security (subjective)" in result
        assert result["Security"]["detectors"].get("security")
        assert result["Security (subjective)"]["detectors"].get("subjective_assessment")

    def test_no_collision_no_suffix(self):
        """When there's no collision, no suffix should be added."""
        issues = {}
        potentials = {}
        assessments = {"naming_quality": {"score": 80}}
        result = compute_dimension_scores(
            issues, potentials, subjective_assessments=assessments
        )
        assert "Naming quality" in result
        assert "Naming quality (subjective)" not in result

    def test_multiple_collisions(self):
        """Multiple assessment dims that collide get suffixed independently."""
        issues = _issues_dict(
            _issue("security", status="open"),
            _issue("test_coverage", status="open"),
        )
        potentials = {"security": 10, "test_coverage": 10}
        assessments = {
            "security": {"score": 50},
            "test_health": {"score": 70},
        }
        result = compute_dimension_scores(
            issues, potentials, subjective_assessments=assessments
        )
        assert "Security" in result
        assert "Security (subjective)" in result
        assert "Test health" in result
        assert "Test Health (subjective)" in result


class TestDisplayNames:
    def test_display_names_cover_all_review_dimensions(self):
        """DISPLAY_NAMES covers all review dimensions."""
        from amussis.intelligence.review import DIMENSIONS as REVIEW_DIMS

        missing = [dim for dim in REVIEW_DIMS if dim not in DISPLAY_NAMES]
        assert missing == [], f"review dimensions without a display name: {missing}"

    def test_display_names_fit_scorecard(self):
        """All display names are at most 18 chars (fits ~120px monospace column)."""
        for dim_name, display in DISPLAY_NAMES.items():
            assert len(display) <= 18, (
                f"DISPLAY_NAMES[{dim_name!r}] = {display!r} is {len(display)} chars (max 18)"
            )


class TestHealthBreakdownRegression:
    def test_breakdown_exposes_pool_entries(self):
        issues = _issues_dict(
            _issue("unused", status="open"),
        )
        potentials = {"unused": 10}
        scores = compute_dimension_scores(issues, potentials)
        breakdown = compute_health_breakdown(scores)

        assert "mechanical_fraction" in breakdown
        assert "subjective_fraction" in breakdown
        assert isinstance(breakdown["entries"], list)
        assert any(entry.get("pool") == "mechanical" for entry in breakdown["entries"])
