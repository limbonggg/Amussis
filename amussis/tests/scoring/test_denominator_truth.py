"""Score denominators must mean what the score and its docs say they mean.

C3 — ``HOLISTIC_MULTIPLIER`` is a display/priority weight, never a score
     weight. A detector's numerator is measured in that detector's denominator
     unit (one check, i.e. one file for the file-based detectors), and a
     holistic finding names no file, so no multiple of it can be divided by a
     pool sized in files.
C5 — a subjective dimension's score is the imported assessment. Open review
     issues are disclosed as ``failing`` and never scored: the findings and the
     assessment come from the same review.

(C4, the zone-adjusted ``layer_violation`` denominator, is a Python phase
behaviour and is tested beside the phase in
``amussis/tests/detectors/test_layer_violation_denominator.py``.)
"""

from __future__ import annotations

from functools import partial

import pytest

from amussis.engine._scoring.detection import detector_stats_by_mode
from amussis.engine._scoring.policy.core import is_failure
from amussis.engine._scoring.subjective.core import append_subjective_dimensions

def _issue(
    detector: str,
    *,
    status: str = "open",
    confidence: str = "high",
    file: str = "a.py",
    zone: str = "production",
    detail: dict | None = None,
) -> dict:
    issue = {
        "detector": detector,
        "status": status,
        "confidence": confidence,
        "file": file,
        "zone": zone,
    }
    if detail is not None:
        issue["detail"] = detail
    return issue

def _issues_dict(*issues: dict) -> dict:
    return {str(index): issue for index, issue in enumerate(issues)}

class TestHolisticIsNotAScoreWeight:
    """C3: the 10x weight ranks work; it is not a check in any pool."""

    def test_holistic_finding_scores_like_a_file_finding(self):
        """One holistic finding costs one capped file check, not ten.

        Before: the numerator added ``confidence * 10`` with no per-file cap,
        so this single finding scored ``10 / 10`` and zeroed the detector.
        """
        holistic = _issue("smells", file=".", detail={"holistic": True})
        rate, failing, weighted = detector_stats_by_mode(
            "smells", _issues_dict(holistic), 10
        )["lenient"]

        assert failing == 1
        assert weighted == pytest.approx(1.0)
        assert rate == pytest.approx(0.9)

    def test_holistic_findings_obey_the_per_file_cap(self):
        """Many holistic findings are capped like any other file's findings.

        Before: each one added 10.0, so ten of them asked for 100 failure
        units out of a ten-file pool. A score cannot be driven below zero, so
        the excess was silently discarded -- and the whole dimension with it.
        """
        issues = _issues_dict(
            *[
                _issue("smells", file=".", detail={"holistic": True})
                for _ in range(10)
            ]
        )
        rate, failing, weighted = detector_stats_by_mode("smells", issues, 10)[
            "lenient"
        ]

        assert failing == 10
        assert weighted == pytest.approx(2.0)
        assert rate == pytest.approx(0.8)

    def test_holistic_display_weight_is_unchanged(self):
        """The constant still ranks holistic work at 10x on the issue list."""
        from amussis.base.output.issues import issue_weight

        holistic = _issue("review", file=".", detail={"holistic": True})
        holistic["id"] = "review::.::holistic::naming_quality::x"
        plain = _issue("review", file="a.py")
        plain["id"] = "review::.::x"

        assert issue_weight(holistic)[0] == pytest.approx(10.0)
        assert issue_weight(plain)[0] == pytest.approx(1.0)

def _subjective_entry(
    issues: dict,
    assessment: dict | None,
) -> dict:
    results: dict = {}
    append_subjective_dimensions(
        results,
        issues,
        assessment,
        partial(is_failure, mode="lenient"),
    )
    return results["Naming quality"]

class TestSubjectiveScoreIsTheAssessment:
    """C5: findings are the evidence behind the verdict, not a second score."""

    def test_open_review_findings_are_disclosed_but_not_scored(self):
        """Five open findings do not move an 80/100 assessment."""
        findings = _issues_dict(
            *[
                _issue(
                    "review",
                    file=".",
                    detail={"holistic": True, "dimension": "naming_quality"},
                )
                for _ in range(5)
            ]
        )
        entry = _subjective_entry(findings, {"naming_quality": {"score": 80}})
        meta = entry["detectors"]["subjective_assessment"]

        assert entry["score"] == pytest.approx(80.0)
        assert entry["failing"] == 5
        assert meta["pass_rate"] == pytest.approx(0.8)
        assert meta["weighted_failures"] == pytest.approx(2.0)
        assert meta["placeholder"] is False

    def test_findings_alone_do_not_produce_a_score(self):
        """Evidence without an assessment is a placeholder, not a pass rate.

        This is what makes the doc's old claim (open findings *determine* the
        pass rate) impossible to satisfy: the findings carry no verdict, and
        the dimension is reported as unassessed instead of as a measured zero.
        """
        findings = _issues_dict(
            *[
                _issue(
                    "review",
                    file=".",
                    detail={"holistic": True, "dimension": "naming_quality"},
                )
                for _ in range(3)
            ]
        )
        entry = _subjective_entry(findings, None)
        meta = entry["detectors"]["subjective_assessment"]

        assert entry["failing"] == 3
        assert meta["pass_rate"] == 0.0
        assert meta["placeholder"] is True

    def test_assessment_is_the_only_input_to_the_pass_rate(self):
        """Same assessment, wildly different evidence, identical score."""
        clean = _subjective_entry({}, {"naming_quality": {"score": 64}})
        noisy = _subjective_entry(
            _issues_dict(
                *[
                    _issue(
                        "review",
                        file=".",
                        detail={"holistic": True, "dimension": "naming_quality"},
                    )
                    for _ in range(9)
                ]
            ),
            {"naming_quality": {"score": 64}},
        )

        assert clean["score"] == noisy["score"] == pytest.approx(64.0)
        assert clean["detectors"]["subjective_assessment"]["pass_rate"] == (
            noisy["detectors"]["subjective_assessment"]["pass_rate"]
        )
        assert noisy["failing"] == 9
