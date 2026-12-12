"""Tests for amussis.scoring — objective dimension-based scoring system."""

from __future__ import annotations

import pytest

from amussis.engine._scoring.detection import (
    detector_pass_rate,
    merge_potentials,
)
from amussis.engine._scoring.policy.core import (
    SUBJECTIVE_CHECKS,
    Dimension,
)
from amussis.engine._scoring.results.core import (
    compute_dimension_scores,
    compute_health_breakdown,
    compute_health_score,
    compute_score_bundle,
    compute_score_impact,
    get_dimension_for_detector,
)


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


class TestMergePotentials:
    def test_multiple_languages(self):
        potentials_by_lang = {
            "python": {"unused": 50, "smells": 30},
            "typescript": {"unused": 100, "smells": 60},
        }
        result = merge_potentials(potentials_by_lang)
        assert result == {"unused": 150, "smells": 90}

    def test_empty_input(self):
        assert merge_potentials({}) == {}

    def test_single_language(self):
        potentials = {"python": {"unused": 10, "logs": 5}}
        result = merge_potentials(potentials)
        assert result == {"unused": 10, "logs": 5}

    def test_non_overlapping_detectors(self):
        potentials_by_lang = {
            "python": {"unused": 20},
            "typescript": {"smells": 40},
        }
        result = merge_potentials(potentials_by_lang)
        assert result == {"unused": 20, "smells": 40}

    def test_three_languages(self):
        potentials_by_lang = {
            "python": {"unused": 10},
            "typescript": {"unused": 20},
            "go": {"unused": 30},
        }
        result = merge_potentials(potentials_by_lang)
        assert result == {"unused": 60}


class TestDetectorPassRate:
    def test_zero_potential_returns_perfect(self):
        issues = _issues_dict(_issue("unused"))
        rate, issues, weighted = detector_pass_rate("unused", issues, 0)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_negative_potential_returns_perfect(self):
        rate, issues, weighted = detector_pass_rate("unused", {}, -5)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_all_passing_no_issues(self):
        rate, issues, weighted = detector_pass_rate("unused", {}, 100)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_all_passing_only_resolved_issues(self):
        issues = _issues_dict(
            _issue("unused", status="resolved"),
            _issue("unused", status="resolved"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 50)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_some_failures_high_confidence(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("unused", status="open", confidence="high"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 2
        assert weighted == 2.0
        assert rate == pytest.approx(8.0 / 10.0)

    def test_some_failures_medium_confidence(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="medium"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == pytest.approx(0.7)
        assert rate == pytest.approx(9.3 / 10.0)

    def test_some_failures_low_confidence(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="low"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == pytest.approx(0.3)
        assert rate == pytest.approx(9.7 / 10.0)

    def test_mixed_confidence(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("unused", status="open", confidence="medium"),
            _issue("unused", status="open", confidence="low"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 3
        assert weighted == pytest.approx(2.0)
        assert rate == pytest.approx(8.0 / 10.0)

    def test_filters_by_detector(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("logs", status="open", confidence="high"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == 1.0

    def test_excludes_non_production_zones(self):
        issues = _issues_dict(
            _issue("unused", status="open", zone="production"),
            _issue("unused", status="open", zone="test"),
            _issue("unused", status="open", zone="config"),
            _issue("unused", status="open", zone="generated"),
            _issue("unused", status="open", zone="vendor"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == 1.0

    def test_script_zone_not_excluded(self):
        """Script zone is NOT in EXCLUDED_ZONES, so it should count."""
        issues = _issues_dict(
            _issue("unused", status="open", zone="script"),
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == 1.0


    def test_lenient_mode_ignores_wontfix(self):
        issues = _issues_dict(
            _issue("unused", status="open"),
            _issue("unused", status="wontfix"),
        )
        rate, issues, weighted = detector_pass_rate(
            "unused", issues, 10, strict=False
        )
        assert issues == 1
        assert weighted == 1.0

    def test_strict_mode_counts_wontfix(self):
        issues = _issues_dict(
            _issue("unused", status="open"),
            _issue("unused", status="wontfix"),
        )
        rate, issues, weighted = detector_pass_rate(
            "unused", issues, 10, strict=True
        )
        assert issues == 2
        assert weighted == 2.0
        assert rate == pytest.approx(8.0 / 10.0)


    def test_file_based_detector_uses_tiered_per_file_cap(self):
        """For 'smells', heavy same-file concentration lifts the per-file cap."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("smells", issues, 10)
        assert issues == 3
        assert weighted == pytest.approx(1.5)
        assert rate == pytest.approx(8.5 / 10.0)

    def test_file_based_detector_multiple_files(self):
        """Smells across two files: each file still caps independently."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="b.py"),
        )
        rate, issues, weighted = detector_pass_rate("smells", issues, 10)
        assert issues == 3
        assert weighted == 2.0
        assert rate == pytest.approx(8.0 / 10.0)

    def test_file_based_low_confidence_no_cap_needed(self):
        """Low confidence per file doesn't exceed 1.0, no capping needed."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="low", file="a.py"),
            _issue("smells", status="open", confidence="low", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("smells", issues, 10)
        assert issues == 2
        assert weighted == pytest.approx(0.6)

    def test_file_based_high_count_uses_highest_tier_cap(self):
        """6+ issues in one file are capped at 2.0 (not 1.0)."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("smells", status="open", confidence="high", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("smells", issues, 10)
        assert issues == 6
        assert weighted == pytest.approx(2.0)
        assert rate == pytest.approx(8.0 / 10.0)

    def test_file_based_tiered_cap_respects_confidence_weights(self):
        """Tiering raises the cap, but low-confidence raw weight still applies."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="low", file="a.py"),
            _issue("smells", status="open", confidence="low", file="a.py"),
            _issue("smells", status="open", confidence="low", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("smells", issues, 10)
        assert issues == 3
        assert weighted == pytest.approx(0.9)
        assert rate == pytest.approx(9.1 / 10.0)

    def test_dict_keys_is_file_based(self):
        """dict_keys detector should also use file-based tiered capping."""
        issues = _issues_dict(
            _issue("dict_keys", status="open", confidence="high", file="a.py"),
            _issue("dict_keys", status="open", confidence="high", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("dict_keys", issues, 10)
        assert issues == 2
        assert weighted == 1.0

    def test_test_coverage_is_file_based(self):
        """test_coverage detector uses loc_weight from detail, not confidence."""
        f1 = _issue("test_coverage", status="open", confidence="high", file="a.py")
        f1["detail"] = {"loc_weight": 5.0}
        issues = _issues_dict(f1)
        rate, issues, weighted = detector_pass_rate("test_coverage", issues, 100)
        assert issues == 1
        assert weighted == pytest.approx(5.0)

    def test_test_coverage_per_file_cap(self):
        """Multiple issues for the same file are capped at one file's loc_weight."""
        f1 = _issue("test_coverage", status="open", confidence="high", file="a.py")
        f1["detail"] = {"loc_weight": 5.0}
        f2 = _issue("test_coverage", status="open", confidence="high", file="a.py")
        f2["detail"] = {"loc_weight": 5.0}
        f3 = _issue("test_coverage", status="open", confidence="high", file="a.py")
        f3["detail"] = {"loc_weight": 5.0}
        issues = _issues_dict(f1, f2, f3)
        rate, issues, weighted = detector_pass_rate("test_coverage", issues, 100)
        assert issues == 3
        assert weighted == pytest.approx(5.0)

    def test_test_coverage_loc_weight_default(self):
        """test_coverage issues without loc_weight default to 1.0."""
        issues = _issues_dict(
            _issue("test_coverage", status="open", confidence="high", file="a.py"),
        )
        rate, issues, weighted = detector_pass_rate("test_coverage", issues, 10)
        assert issues == 1
        assert weighted == pytest.approx(1.0)

    def test_test_coverage_large_vs_small_files(self):
        """Large untested files contribute more to score than small ones."""
        import math

        f_large = _issue("test_coverage", status="open", file="big.py")
        f_large["detail"] = {"loc_weight": min(math.sqrt(500), 50)}
        f_small = _issue("test_coverage", status="open", file="small.py")
        f_small["detail"] = {"loc_weight": min(math.sqrt(15), 50)}

        large_only = _issues_dict(f_large)
        _, _, w_large = detector_pass_rate("test_coverage", large_only, 100)
        small_only = _issues_dict(f_small)
        _, _, w_small = detector_pass_rate("test_coverage", small_only, 100)
        assert w_large / w_small > 5

    def test_pass_rate_floor_at_zero(self):
        """Pass rate can't go below 0.0 even with huge weighted failures."""
        issues = _issues_dict(
            *[_issue("unused", status="open", confidence="high") for _ in range(20)]
        )
        rate, issues, weighted = detector_pass_rate("unused", issues, 5)
        assert rate == 0.0
        assert issues == 20
        assert weighted == 20.0

    def test_missing_confidence_defaults_to_medium(self):
        """If confidence key is missing, weight defaults to 0.7."""
        issue_no_conf = {
            "detector": "unused",
            "status": "open",
            "file": "a.py",
            "zone": "production",
        }
        issues = {"0": issue_no_conf}
        rate, issues, weighted = detector_pass_rate("unused", issues, 10)
        assert issues == 1
        assert weighted == pytest.approx(0.7)


class TestComputeDimensionScores:
    def test_no_issues_all_potentials(self):
        potentials = {"unused": 100, "logs": 50}
        result = compute_dimension_scores({}, potentials)
        assert "Code quality" in result
        assert result["Code quality"]["score"] == 100.0
        # Tier 4: the dimension reports the max tier among its detectors
        # (satd is tier 4).
        assert result["Code quality"]["tier"] == 4
        assert result["Code quality"]["checks"] == 150
        assert result["Code quality"]["failing"] == 0

    def test_one_failure_in_many_checks_is_not_perfect(self):
        """Rounding must not manufacture a perfect score.

        One finding in 2000 checks is 99.95, which ``round(…, 1)`` turns into
        100.0 -- a dimension printed as clean while ``failing`` says 1.  The
        score nobody investigates must not be the one the display invents.
        """
        issues = _issues_dict(_issue("unused", status="open", confidence="high"))
        result = compute_dimension_scores(issues, {"unused": 2000})

        dim = result["Code quality"]
        assert dim["failing"] == 1
        assert dim["score"] < 100.0
        assert dim["score"] == 99.9

    def test_perfect_dimension_still_reports_100(self):
        """The clamp is only for imperfect dimensions."""
        result = compute_dimension_scores({}, {"unused": 2000})

        assert result["Code quality"]["score"] == 100.0
        assert result["Code quality"]["failing"] == 0

    def test_score_just_below_the_boundary_is_untouched(self):
        """A dimension already rounding below 100 keeps its own number."""
        issues = _issues_dict(_issue("unused", status="open", confidence="high"))
        result = compute_dimension_scores(issues, {"unused": 1000})

        assert result["Code quality"]["score"] == 99.9

    def test_skips_dimensions_with_zero_potential(self):
        potentials = {"structural": 100}
        result = compute_dimension_scores({}, potentials)
        assert "File health" in result
        assert "Duplication" not in result

    def test_no_potentials_unassessed_dims_start_at_zero(self):
        """Unassessed dimensions with no review issues start at 0%."""
        result = compute_dimension_scores({}, {})
        assert "Code quality" not in result
        assert "Naming quality" in result
        assert result["Naming quality"]["score"] == 0.0
        det = result["Naming quality"]["detectors"]["subjective_assessment"]
        assert det["placeholder"] is True

    def test_unassessed_dim_with_review_issues_still_zero(self):
        """Review issues don't drive score — unassessed placeholders stay at 0."""
        f = _issue("review", status="open", file="a.py")
        f["detail"] = {"dimension": "naming_quality"}
        issues = _issues_dict(f)
        result = compute_dimension_scores(issues, {})
        assert "Naming quality" in result
        assert result["Naming quality"]["score"] == 0.0
        assert result["Naming quality"]["failing"] == 1
        det = result["Naming quality"]["detectors"]["subjective_assessment"]
        assert det["placeholder"] is True

    def test_with_some_issues(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("unused", status="open", confidence="high"),
        )
        potentials = {"unused": 10}
        result = compute_dimension_scores(issues, potentials)
        assert "Code quality" in result
        dim = result["Code quality"]
        assert dim["score"] == 80.0
        assert dim["failing"] == 2
        assert dim["checks"] == 10
        assert "unused" in dim["detectors"]

    def test_multi_detector_dimension(self):
        """Dimension with multiple detectors pools potentials."""
        issues = _issues_dict(
            _issue("smells", status="open", confidence="high", file="a.py"),
            _issue("react", status="open", confidence="high", file="b.tsx"),
        )
        potentials = {"smells": 50, "react": 50}
        result = compute_dimension_scores(issues, potentials)
        dim = result["Code quality"]
        assert dim["score"] == 98.0
        assert dim["checks"] == 100
        assert dim["failing"] == 2
        assert "smells" in dim["detectors"]
        assert "react" in dim["detectors"]

    def test_strict_mode_propagates(self):
        issues = _issues_dict(
            _issue("unused", status="wontfix"),
        )
        potentials = {"unused": 10}

        lenient = compute_dimension_scores(issues, potentials, strict=False)
        strict = compute_dimension_scores(issues, potentials, strict=True)

        assert lenient["Code quality"]["score"] == 100.0
        assert strict["Code quality"]["score"] == 90.0

    def test_dimension_with_partial_detectors(self):
        """Only detectors with nonzero potential contribute."""
        potentials = {"naming": 20}
        issues = _issues_dict(
            _issue("naming", status="open", confidence="high"),
        )
        result = compute_dimension_scores(issues, potentials)
        dim = result["Code quality"]
        assert dim["checks"] == 20
        assert dim["failing"] == 1
        assert "naming" in dim["detectors"]
        assert "orphaned" not in dim["detectors"]


class TestComputeHealthScore:
    def test_empty_returns_100(self):
        assert compute_health_score({}) == 100.0

    def test_single_dimension_perfect(self):
        scores = {
            "Code quality": {
                "score": 100.0,
                "tier": 3,
                "checks": 200,
                "failing": 0,
                "detectors": {},
            }
        }
        assert compute_health_score(scores) == 100.0


class TestVerifiedStrictInvariant:
    """verified <= strict <= overall for every payload shape.

    The three channels are nested by construction for a fresh measurement;
    the *missing-key* fallbacks preserve the nesting for legacy/sparse
    persisted rows (missing verified reads strict, missing strict reads
    lenient); and the aggregate clamps each stricter channel to the
    channel below it, so a *present-but-corrupt* field — which keeps its
    per-field absent default 0.0 in its own channel — can no longer invert
    the tuple either (S2 residual). Recorded dimension values are never
    rewritten; the clamp is a property of the aggregate only, pinned in
    ``test_corrupt_present_fields_keep_per_channel_zero``.
    """

    @staticmethod
    def _dims(rows: list[tuple[float, float, float]]) -> dict:
        return {
            f"Dim {index}": {
                "score": score,
                "strict": strict,
                "verified_strict_score": verified,
                "checks": 400,
                "tier": 1,
                "detectors": {"structural": {"potential": 400}},
            }
            for index, (score, strict, verified) in enumerate(rows)
        }

    def test_missing_verified_key_reads_the_strict_value(self):
        dims = {
            "File health": {
                "score": 100.0,
                "strict": 40.0,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }
        assert compute_health_score(dims, score_key="verified_strict_score") == 40.0
        assert compute_health_score(dims, score_key="verified_strict_score") <= (
            compute_health_score(dims, score_key="strict")
        )

    def test_missing_verified_and_strict_keys_read_the_lenient_value(self):
        dims = {
            "File health": {
                "score": 63.0,
                "checks": 400,
                "detectors": {"structural": {"potential": 400}},
            }
        }
        assert compute_health_score(dims, score_key="strict") == 63.0
        assert compute_health_score(dims, score_key="verified_strict_score") == 63.0

    def test_corrupt_verified_value_reads_zero_not_the_lenient_score(self):
        for corrupt in ("n/a", None, True, float("nan"), float("inf"), 150, -5):
            dims = {
                "File health": {
                    "score": 100.0,
                    "strict": 90.0,
                    "verified_strict_score": corrupt,
                    "checks": 400,
                    "detectors": {"structural": {"potential": 400}},
                }
            }
            assert (
                compute_health_score(dims, score_key="verified_strict_score") == 0.0
            ), corrupt
            assert compute_health_score(
                dims, score_key="verified_strict_score"
            ) <= compute_health_score(dims, score_key="strict")

    def test_ordering_holds_across_payload_shapes(self):
        shapes = [
            self._dims([(100.0, 90.0, 80.0), (60.0, 50.0, 40.0)]),
            {
                "A": {"score": 100.0, "checks": 400, "detectors": {}},
                "B": {
                    "score": 80.0,
                    "strict": 30.0,
                    "checks": 400,
                    "detectors": {},
                },
                "C": {
                    "score": 90.0,
                    "strict": 70.0,
                    "verified_strict_score": 20.0,
                    "checks": 400,
                    "detectors": {},
                },
            },
            self._dims([(100.0, 100.0, 100.0)]),
            self._dims([(55.0, 55.0, 55.0), (0.0, 0.0, 0.0)]),
            {
                "A": {
                    "score": 100.0,
                    "strict": 80.0,
                    "verified_strict_score": "n/a",
                    "checks": 400,
                    "detectors": {},
                }
            },
            {
                "A": {
                    "score": 100.0,
                    "strict": "n/a",
                    "checks": 400,
                    "detectors": {},
                }
            },
        ]
        for dims in shapes:
            overall = compute_health_score(dims)
            strict = compute_health_score(dims, score_key="strict")
            verified = compute_health_score(
                dims, score_key="verified_strict_score"
            )
            assert verified <= strict <= overall, dims

    def test_corrupt_present_fields_keep_per_channel_zero(self):
        """A corrupt field keeps 0.0 in its own channel; the aggregate clamps.

        The missing-key ladder (verified→strict→lenient) preserves the
        ordering for legacy/sparse rows, and a field that is present and
        unreadable keeps the documented per-field absent default instead of
        borrowing a neighbour channel's value. What changes (S2 residual)
        is the *aggregate*: each stricter channel is capped at the channel
        below, so the tuple can never invert even though the corrupt field
        still reads 0.0 in its own channel:

        * strict corrupt + verified readable → strict 0.0, verified clamped
          to strict (0.0), lenient untouched.
        * lenient corrupt + strict readable → overall 0.0, strict and
          verified clamped to overall (0.0).
        """
        base = {"checks": 400, "detectors": {"structural": {"potential": 400}}}

        strict_corrupt = {
            "Dim": {
                "score": 100.0,
                "strict": "n/a",
                "verified_strict_score": 10.0,
                **base,
            }
        }
        assert compute_health_score(strict_corrupt) == 100.0
        assert compute_health_score(strict_corrupt, score_key="strict") == 0.0
        assert (
            compute_health_score(
                strict_corrupt, score_key="verified_strict_score"
            )
            == 0.0
        )

        lenient_corrupt = {
            "Dim": {
                "score": "n/a",
                "strict": 90.0,
                "verified_strict_score": 80.0,
                **base,
            }
        }
        assert compute_health_score(lenient_corrupt) == 0.0
        assert compute_health_score(lenient_corrupt, score_key="strict") == 0.0
        assert (
            compute_health_score(
                lenient_corrupt, score_key="verified_strict_score"
            )
            == 0.0
        )

    def test_fresh_bundle_channels_are_ordered(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("unused", status="wontfix", confidence="high"),
            _issue("unused", status="fixed", confidence="high"),
            _issue("unused", status="false_positive", confidence="high"),
        )
        bundle = compute_score_bundle(issues, {"unused": 10})
        assert (
            bundle.verified_strict_score
            <= bundle.strict_score
            <= bundle.overall_score
        )


class TestComputeScoreBundle:
    def test_auto_resolved_and_false_positive_have_distinct_evidence_semantics(self):
        auto_resolved = compute_score_bundle(
            _issues_dict(_issue("unused", status="auto_resolved")),
            {"unused": 10},
        )
        false_positive = compute_score_bundle(
            _issues_dict(_issue("unused", status="false_positive")),
            {"unused": 10},
        )
        corroborated = compute_score_bundle(
            _issues_dict(
                _issue("unused", status="false_positive")
                | {"resolution_attestation": {"scan_verified": True}}
            ),
            {"unused": 10},
        )
        auto_resolved_by_kind = compute_score_bundle(
            _issues_dict(
                _issue("unused", status="auto_resolved")
                | {"resolution_kind": "file_deleted"}
            ),
            {"unused": 10},
        )

        assert auto_resolved.strict_dimension_scores["Code quality"]["score"] == 90.0
        assert auto_resolved.verified_strict_dimension_scores["Code quality"]["score"] == 90.0
        assert auto_resolved_by_kind.strict_dimension_scores["Code quality"]["score"] == 100.0
        assert auto_resolved_by_kind.verified_strict_dimension_scores["Code quality"]["score"] == 100.0
        assert false_positive.strict_dimension_scores["Code quality"]["score"] == 100.0
        assert false_positive.verified_strict_dimension_scores["Code quality"]["score"] == 90.0
        assert corroborated.verified_strict_dimension_scores["Code quality"]["score"] == 100.0

    def test_bundle_mode_dimensions(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
            _issue("unused", status="wontfix", confidence="high"),
            _issue("unused", status="fixed", confidence="high"),
        )
        bundle = compute_score_bundle(issues, {"unused": 10})

        assert bundle.dimension_scores["Code quality"]["score"] == 90.0
        assert bundle.strict_dimension_scores["Code quality"]["score"] == 80.0
        assert bundle.verified_strict_dimension_scores["Code quality"]["score"] == 70.0

        assert bundle.objective_score == 90.0

    def test_bundle_scores_match_health_function(self):
        issues = _issues_dict(
            _issue("unused", status="open", confidence="high"),
        )
        bundle = compute_score_bundle(issues, {"unused": 10})

        assert bundle.overall_score == compute_health_score(bundle.dimension_scores)
        assert bundle.strict_score == compute_health_score(
            bundle.strict_dimension_scores
        )
        assert bundle.verified_strict_score == compute_health_score(
            bundle.verified_strict_dimension_scores
        )


class TestComputeHealthScoreAdditional:
    def test_single_dimension_partial(self):
        scores = {
            "Code quality": {
                "score": 80.0,
                "tier": 3,
                "checks": 200,
                "failing": 5,
                "detectors": {},
            }
        }
        assert compute_health_score(scores) == 80.0

    def test_weighted_average(self):
        """Mechanical pool uses configured per-dimension weights (equal by default)."""
        scores = {
            "Code quality": {
                "score": 100.0,
                "tier": 3,
                "checks": 200,
                "failing": 0,
                "detectors": {},
            },
            "Security": {
                "score": 50.0,
                "tier": 4,
                "checks": 200,
                "failing": 10,
                "detectors": {},
            },
        }
        assert compute_health_score(scores) == pytest.approx(75.0, abs=0.1)

    def test_sample_dampening(self):
        """Dimensions with fewer than MIN_SAMPLE checks get dampened weight."""
        scores = {
            "Code quality": {
                "score": 100.0,
                "tier": 3,
                "checks": 200,
                "failing": 0,
                "detectors": {},
            },
            "Security": {
                "score": 0.0,
                "tier": 4,
                "checks": 20,
                "failing": 10,
                "detectors": {},
            },
        }
        result = compute_health_score(scores)
        assert result == pytest.approx(90.9, abs=0.1)

    def test_all_zero_checks_returns_100(self):
        """If all dimensions have zero checks, effective weight is 0 -> 100."""
        scores = {
            "Code quality": {
                "score": 50.0,
                "tier": 3,
                "checks": 0,
                "failing": 0,
                "detectors": {},
            },
        }
        assert compute_health_score(scores) == 100.0


class TestComputeHealthBreakdown:
    def test_reports_pool_blend_and_dimension_drag(self):
        scores = {
            "Code quality": {
                "score": 100.0,
                "tier": 3,
                "checks": 200,
                "failing": 0,
                "detectors": {},
            },
            "High elegance": {
                "score": 80.0,
                "tier": 4,
                "checks": SUBJECTIVE_CHECKS,
                "failing": 0,
                "detectors": {"subjective_assessment": {"configured_weight": 22.0}},
            },
        }
        breakdown = compute_health_breakdown(scores)
        # D-C: one dimension of weight 22 out of the configured 123 spends
        # only its coverage share of the 75% budget; the remainder goes to
        # mechanical. Full coverage (all 20) restores 0.25/0.75 exactly —
        # see test_channel_correctness.py.
        expected_subjective = 0.75 * 22.0 / 123.0
        assert breakdown["subjective_fraction"] == pytest.approx(
            expected_subjective
        )
        assert breakdown["mechanical_fraction"] == pytest.approx(
            1.0 - expected_subjective
        )
        assert breakdown["overall_score"] == pytest.approx(
            100.0 * (1.0 - expected_subjective) + 80.0 * expected_subjective,
            abs=0.1,
        )

        rows = {entry["name"]: entry for entry in breakdown["entries"]}
        assert rows["High elegance"]["pool"] == "subjective"
        assert rows["High elegance"]["overall_drag"] == pytest.approx(
            expected_subjective * 20.0, abs=0.1
        )
        assert rows["Code quality"]["pool"] == "mechanical"
        assert rows["Code quality"]["overall_contribution"] == pytest.approx(
            100.0 * (1.0 - expected_subjective), abs=0.1
        )

    def test_mechanical_only_falls_back_to_full_mechanical_fraction(self):
        scores = {
            "Code quality": {
                "score": 90.0,
                "tier": 3,
                "checks": 200,
                "failing": 0,
                "detectors": {},
            }
        }
        breakdown = compute_health_breakdown(scores)
        assert breakdown["mechanical_fraction"] == pytest.approx(1.0)
        assert breakdown["subjective_fraction"] == pytest.approx(0.0)
        assert breakdown["overall_score"] == pytest.approx(90.0, abs=0.1)


class TestGetDimensionForDetector:
    def test_known_detector_unused(self):
        dim = get_dimension_for_detector("unused")
        assert dim is not None
        assert dim.name == "Code quality"
        # Tier 4 since the SATD detector joined Code quality: a dimension
        # reports the max tier among its detectors.
        assert dim.tier == 4

    def test_known_detector_smells(self):
        dim = get_dimension_for_detector("smells")
        assert dim is not None
        assert dim.name == "Code quality"

    def test_known_detector_cycles(self):
        dim = get_dimension_for_detector("cycles")
        assert dim is not None
        assert dim.name == "Security"
        assert dim.tier == 4

    def test_known_detector_props(self):
        dim = get_dimension_for_detector("props")
        assert dim is not None
        assert dim.name == "Code quality"

    def test_unknown_detector(self):
        assert get_dimension_for_detector("nonexistent_detector") is None

    def test_returns_dimension_dataclass(self):
        dim = get_dimension_for_detector("logs")
        assert isinstance(dim, Dimension)
        assert dim.name == "Code quality"
        assert "logs" in dim.detectors

    def test_mixed_tier_dimension_reports_a_deterministic_max_tier(self):
        """A dimension's tier is the max over its detectors, not first-seen.

        ``Code quality`` mixes tier 2 (next_lint/clippy_warning), tier 3
        (unused/smells) and tier 4 (satd); ``Test health`` mixes 2, 3 and 4. First-seen made the
        reported tier depend on registry insertion order and hid the most severe
        component. Max is stable under any registration order and preserves the
        value the status table already shows. Per-issue tiers are set from the
        issue's own detector and are unaffected.
        """
        from amussis.engine._scoring.policy.core import (
            DETECTOR_SCORING_POLICIES,
            DIMENSIONS,
            _build_dimensions,
        )

        expected: dict[str, int] = {}
        for policy in DETECTOR_SCORING_POLICIES.values():
            if policy.dimension is None or policy.tier is None:
                continue
            expected[policy.dimension] = max(expected.get(policy.dimension, policy.tier), policy.tier)
        assert {d.name: d.tier for d in DIMENSIONS} == expected
        assert next(d for d in DIMENSIONS if d.name == "Code quality").tier == 4
        assert next(d for d in DIMENSIONS if d.name == "Test health").tier == 4

        items = sorted(DETECTOR_SCORING_POLICIES.items(), key=lambda kv: kv[1].tier or 0)
        saved = dict(DETECTOR_SCORING_POLICIES)
        try:
            DETECTOR_SCORING_POLICIES.clear()
            DETECTOR_SCORING_POLICIES.update(dict(items))
            rebuilt = {d.name: d.tier for d in _build_dimensions()}
        finally:
            DETECTOR_SCORING_POLICIES.clear()
            DETECTOR_SCORING_POLICIES.update(saved)
        assert rebuilt == expected


class TestComputeScoreImpact:
    def _make_dimension_scores(self):
        """Build dimension_scores with one dimension that has issues."""
        return {
            "Code quality": {
                "score": 80.0,
                "tier": 3,
                "checks": 200,
                "failing": 40,
                "detectors": {
                    "unused": {
                        "potential": 200,
                        "pass_rate": 0.8,
                        "failing": 40,
                        "weighted_failures": 40.0,
                    },
                },
            },
        }

    def test_fixing_issues_improves_score(self):
        scores = self._make_dimension_scores()
        potentials = {"unused": 200}
        impact = compute_score_impact(scores, potentials, "unused", 10)
        assert impact > 0

    def test_unknown_detector_returns_zero(self):
        scores = self._make_dimension_scores()
        potentials = {"unused": 200}
        impact = compute_score_impact(scores, potentials, "nonexistent", 10)
        assert impact == 0.0

    def test_detector_not_in_dimension_scores(self):
        """Detector exists in DIMENSIONS but dimension not in scores."""
        scores = {}
        potentials = {"unused": 200}
        impact = compute_score_impact(scores, potentials, "unused", 10)
        assert impact == 0.0

    def test_zero_potential_returns_zero(self):
        scores = self._make_dimension_scores()
        potentials = {"unused": 0}
        impact = compute_score_impact(scores, potentials, "unused", 10)
        assert impact == 0.0

    def test_fixing_all_issues(self):
        scores = self._make_dimension_scores()
        potentials = {"unused": 200}
        impact = compute_score_impact(scores, potentials, "unused", 40)
        assert impact == pytest.approx(20.0, abs=0.1)

    def test_fixing_zero_issues(self):
        scores = self._make_dimension_scores()
        potentials = {"unused": 200}
        impact = compute_score_impact(scores, potentials, "unused", 0)
        assert impact == 0.0

    def test_does_not_mutate_input(self):
        scores = self._make_dimension_scores()
        original_score = scores["Code quality"]["score"]
        potentials = {"unused": 200}
        compute_score_impact(scores, potentials, "unused", 10)
        assert scores["Code quality"]["score"] == original_score

    def test_multi_dimension_impact(self):
        """Impact is computed relative to the full set of dimensions."""
        scores = {
            "Code quality": {
                "score": 80.0,
                "tier": 3,
                "checks": 200,
                "failing": 40,
                "detectors": {
                    "unused": {
                        "potential": 200,
                        "pass_rate": 0.8,
                        "failing": 40,
                        "weighted_failures": 40.0,
                    },
                },
            },
            "Security": {
                "score": 100.0,
                "tier": 4,
                "checks": 200,
                "failing": 0,
                "detectors": {
                    "security": {
                        "potential": 200,
                        "pass_rate": 1.0,
                        "failing": 0,
                        "weighted_failures": 0.0,
                    },
                },
            },
        }
        potentials = {"unused": 200, "security": 200}
        impact = compute_score_impact(scores, potentials, "unused", 40)
        assert impact > 0
        assert impact < 20.0


class TestReviewScoringExclusion:
    """Review issues are excluded from detection scoring (assessed via subjective only)."""

    def test_multiplier_constant_still_defined(self):
        """HOLISTIC_MULTIPLIER still exists for display/priority purposes."""
        from amussis.engine._scoring.policy.core import (
            HOLISTIC_MULTIPLIER,
            HOLISTIC_POTENTIAL,
        )

        assert HOLISTIC_MULTIPLIER == 10.0
        assert HOLISTIC_POTENTIAL == 10

    def test_review_issues_return_perfect_score(self):
        """Review detector always returns (1.0, 0, 0.0) — excluded from scoring."""
        f = _issue("review", confidence="high", file=".")
        f["detail"] = {"holistic": True}
        issues = _issues_dict(f)
        rate, issues, weighted = detector_pass_rate("review", issues, 60)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_multiple_review_issues_excluded(self):
        """Multiple review issues still return perfect score."""
        f1 = _issue("review", confidence="high", file=".")
        f1["detail"] = {"holistic": True}
        f2 = _issue("review", confidence="high", file=".")
        f2["detail"] = {"holistic": True}
        issues = _issues_dict(f1, f2)
        rate, issues, weighted = detector_pass_rate("review", issues, 60)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_file_based_review_also_excluded(self):
        """file="." without holistic detail is also excluded for review detector."""
        f = _issue("review", confidence="high", file=".")
        f["detail"] = {}
        issues = _issues_dict(f)
        rate, issues, weighted = detector_pass_rate("review", issues, 60)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0

    def test_mixed_review_issues_excluded(self):
        """Both holistic and file-based review issues are excluded."""
        h = _issue("review", confidence="high", file=".")
        h["detail"] = {"holistic": True}
        r1 = _issue("review", confidence="high", file="src/a.py")
        r2 = _issue("review", confidence="high", file="src/a.py")
        issues = _issues_dict(h, r1, r2)
        rate, issues, weighted = detector_pass_rate("review", issues, 60)
        assert rate == 1.0
        assert issues == 0
        assert weighted == 0.0


