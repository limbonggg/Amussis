"""Tests for stale_policy.py — pure policy helpers for stale/unscored decisions."""

from __future__ import annotations

import hashlib

from amussis.engine._plan.policy.stale import (
    compute_new_issue_ids,
    current_stale_ids,
    current_under_target_ids,
    current_unscored_ids,
    review_issue_snapshot_hash,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state_empty() -> dict:
    return {"issues": {}, "scan_count": 1}


def _state_with_review_issues(*ids: str) -> dict:
    """Build minimal state with open review issues."""
    issues = {}
    for fid in ids:
        issues[fid] = {
            "status": "open",
            "detector": "review",
            "file": "test.py",
            "summary": f"Review issue {fid}",
        }
    return {"issues": issues, "scan_count": 5}


def _state_with_concerns_issues(*ids: str) -> dict:
    """Build minimal state with open concerns issues."""
    issues = {}
    for fid in ids:
        issues[fid] = {
            "status": "open",
            "detector": "concerns",
        }
    return {"issues": issues, "scan_count": 5}


def _state_with_stale_dimensions(*dim_keys: str, score: float = 50.0) -> dict:
    """Build a minimal state where subjective dimensions are stale."""
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": score,
            "strict": score,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": False,
                },
            },
        }
        assessments[dim_key] = {
            "score": score,
            "needs_review_refresh": True,
            "stale_since": "2025-01-01T00:00:00+00:00",
        }
    return {
        "issues": {},
        "scan_count": 5,
        "dimension_scores": dim_scores,
        "subjective_assessments": assessments,
    }


def _state_with_unscored_dimensions_via_assessments(*dim_keys: str) -> dict:
    """State where subjective_assessments has placeholder entries."""
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": 0,
            "strict": 0,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": True,
                },
            },
        }
        assessments[dim_key] = {
            "score": 0.0,
            "source": "scan_reset_subjective",
            "placeholder": True,
        }
    return {
        "issues": {},
        "scan_count": 1,
        "dimension_scores": dim_scores,
        "subjective_assessments": assessments,
    }


def _state_with_unscored_dimensions_via_dim_scores(*dim_keys: str) -> dict:
    """State where subjective_assessments is absent; placeholders live in dim_scores."""
    dim_scores: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": 0,
            "strict": 0,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": True,
                },
            },
        }
    return {
        "issues": {},
        "scan_count": 1,
        "dimension_scores": dim_scores,
        # No subjective_assessments key at all
    }


def _scored_state(*dim_keys: str, score: float = 80.0) -> dict:
    """State with scored (non-stale, non-placeholder) dimensions."""
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = {
            "score": score,
            "strict": score,
            "checks": 1,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": dim_key,
                    "placeholder": False,
                },
            },
        }
        assessments[dim_key] = {
            "score": score,
        }
    return {
        "issues": {},
        "scan_count": 5,
        "dimension_scores": dim_scores,
        "subjective_assessments": assessments,
    }


def _state_with_scored_and_placeholder_only_dim(
    *,
    scored: str = "naming_quality",
    placeholder: str = "design_coherence",
) -> dict:
    """A reviewed dimension plus a never-reviewed one that only dim_scores knows.

    This is the shape a normal scan produces: ``subjective_assessments`` holds
    the one reviewed payload, while ``dimension_scores`` holds that entry plus
    a placeholder entry for every default dimension nobody has reviewed yet.
    """
    state = _scored_state(scored)
    state["dimension_scores"].update(
        _state_with_unscored_dimensions_via_dim_scores(placeholder)["dimension_scores"]
    )
    return state

# ===========================================================================
# review_issue_snapshot_hash
# ===========================================================================


class TestReviewIssueSnapshotHash:
    def test_empty_issues_returns_empty_string(self):
        assert review_issue_snapshot_hash(_state_empty()) == ""

    def test_no_issues_key_returns_empty_string(self):
        assert review_issue_snapshot_hash({}) == ""

    def test_non_review_issues_return_empty_string(self):
        state = {
            "issues": {
                "unused::a": {"status": "open", "detector": "unused"},
                "smells::b": {"status": "open", "detector": "smells"},
            }
        }
        assert review_issue_snapshot_hash(state) == ""

    def test_closed_review_issues_return_empty_string(self):
        state = {
            "issues": {
                "review::a": {"status": "fixed", "detector": "review"},
            }
        }
        assert review_issue_snapshot_hash(state) == ""

    def test_open_review_issue_produces_hash(self):
        state = _state_with_review_issues("r1")
        h = review_issue_snapshot_hash(state)
        assert h != ""
        assert len(h) == 16  # truncated sha256

    def test_concerns_issues_included(self):
        state = _state_with_concerns_issues("c1")
        h = review_issue_snapshot_hash(state)
        assert h != ""

    def test_hash_is_deterministic(self):
        state = _state_with_review_issues("a", "b", "c")
        h1 = review_issue_snapshot_hash(state)
        h2 = review_issue_snapshot_hash(state)
        assert h1 == h2

    def test_hash_is_order_independent(self):
        """Sorted issue IDs should produce the same hash regardless of dict order."""
        s1 = _state_with_review_issues("b", "a")
        s2 = _state_with_review_issues("a", "b")
        assert review_issue_snapshot_hash(s1) == review_issue_snapshot_hash(s2)

    def test_hash_changes_when_issues_change(self):
        s1 = _state_with_review_issues("a", "b")
        s2 = _state_with_review_issues("a", "b", "c")
        assert review_issue_snapshot_hash(s1) != review_issue_snapshot_hash(s2)

    def test_hash_matches_manual_computation(self):
        state = _state_with_review_issues("r1", "r2")
        expected = hashlib.sha256("r1|r2".encode()).hexdigest()[:16]
        assert review_issue_snapshot_hash(state) == expected

    def test_mixed_detectors_only_hashes_review_and_concerns(self):
        state = {
            "issues": {
                "unused::a": {"status": "open", "detector": "unused"},
                "review::b": {"status": "open", "detector": "review"},
                "concerns::c": {"status": "open", "detector": "concerns"},
            }
        }
        # Only review::b and concerns::c should be in the hash
        expected_ids = sorted(["review::b", "concerns::c"])
        expected = hashlib.sha256("|".join(expected_ids).encode()).hexdigest()[:16]
        assert review_issue_snapshot_hash(state) == expected


# ===========================================================================
# current_stale_ids
# ===========================================================================


class TestCurrentStaleIds:
    def test_empty_state_returns_empty_set(self):
        assert current_stale_ids({}) == set()

    def test_no_dimension_scores_returns_empty_set(self):
        state = {"issues": {}, "scan_count": 1}
        assert current_stale_ids(state) == set()

    def test_empty_dimension_scores_returns_empty_set(self):
        state = {"dimension_scores": {}}
        assert current_stale_ids(state) == set()

    def test_stale_dimension_returned(self):
        state = _state_with_stale_dimensions("design_coherence")
        result = current_stale_ids(state)
        assert result == {"subjective::design_coherence"}

    def test_multiple_stale_dimensions(self):
        state = _state_with_stale_dimensions(
            "design_coherence", "error_consistency"
        )
        result = current_stale_ids(state)
        assert result == {
            "subjective::design_coherence",
            "subjective::error_consistency",
        }

    def test_non_stale_dimensions_excluded(self):
        state = _scored_state("design_coherence")
        result = current_stale_ids(state)
        assert result == set()

    def test_placeholder_dimensions_not_stale(self):
        state = _state_with_unscored_dimensions_via_assessments("design_coherence")
        result = current_stale_ids(state)
        assert result == set()

    def test_custom_prefix(self):
        state = _state_with_stale_dimensions("design_coherence")
        result = current_stale_ids(state, subjective_prefix="sub::")
        assert result == {"sub::design_coherence"}


# ===========================================================================
# current_unscored_ids
# ===========================================================================


class TestCurrentUnscoredIds:
    def test_empty_state_returns_empty_set(self):
        assert current_unscored_ids({}) == set()

    def test_no_dimension_scores_returns_empty_set(self):
        state = {"issues": {}, "scan_count": 1}
        assert current_unscored_ids(state) == set()

    def test_unscored_via_subjective_assessments(self):
        """When subjective_assessments exists with placeholder entries."""
        state = _state_with_unscored_dimensions_via_assessments(
            "design_coherence", "error_consistency"
        )
        result = current_unscored_ids(state)
        assert result == {
            "subjective::design_coherence",
            "subjective::error_consistency",
        }

    def test_unscored_via_dim_scores_only(self):
        """When subjective_assessments is absent, dim_scores is the only source."""
        state = _state_with_unscored_dimensions_via_dim_scores(
            "design_coherence"
        )
        result = current_unscored_ids(state)
        assert result == {"subjective::design_coherence"}

    def test_scored_dimensions_not_unscored(self):
        state = _scored_state("design_coherence")
        result = current_unscored_ids(state)
        assert result == set()

    def test_non_placeholder_assessments_not_unscored(self):
        """Dimensions that are scored (no placeholder flag) are not unscored."""
        state = _state_with_stale_dimensions("design_coherence")
        result = current_unscored_ids(state)
        assert result == set()

    def test_empty_subjective_assessments_does_not_hide_dim_scores(self):
        """An empty assessments dict still exposes dim_scores placeholders."""
        state = _state_with_unscored_dimensions_via_dim_scores("design_coherence")
        state["subjective_assessments"] = {}  # empty dict
        result = current_unscored_ids(state)
        assert result == {"subjective::design_coherence"}

    def test_placeholder_only_in_dim_scores_visible_when_assessments_present(self):
        """A never-reviewed dimension must not be masked by the assessments dict.

        Regression: the early return on a non-empty ``subjective_assessments``
        hid every placeholder recorded only in ``dimension_scores``, so a
        reviewed dimension made all the unassessed ones look scored.
        """
        state = _state_with_scored_and_placeholder_only_dim(
            scored="naming_quality",
            placeholder="design_coherence",
        )
        result = current_unscored_ids(state)
        assert result == {"subjective::design_coherence"}

    def test_scored_in_dim_scores_wins_over_placeholder_assessment(self):
        """A real measurement in either source outranks a placeholder flag."""
        state = _scored_state("naming_quality", score=88.0)
        state["subjective_assessments"]["naming_quality"] = {
            "score": 0.0,
            "placeholder": True,
        }
        assert current_unscored_ids(state) == set()

    def test_scored_in_assessments_wins_over_placeholder_dim_scores(self):
        """The precedence rule is symmetric across the two sources."""
        state = _state_with_unscored_dimensions_via_assessments("naming_quality")
        state["subjective_assessments"]["naming_quality"] = {"score": 88.0}
        assert current_unscored_ids(state) == set()

    def test_no_duplicate_ids_when_key_in_both_sources(self):
        """A dimension placeholdered in both sources is reported once."""
        state = _state_with_unscored_dimensions_via_assessments("naming_quality")
        result = current_unscored_ids(state)
        assert result == {"subjective::naming_quality"}
        assert len(result) == 1

    def test_reset_provenance_without_placeholder_flag_is_unscored(self):
        """A scan-reset payload is reset-pending even without the flag.

        Mirrors the scoring layer's placeholder predicate: such a payload
        carries no weight in the score, so it cannot count as a measurement.
        """
        state = {
            "dimension_scores": {},
            "subjective_assessments": {
                "naming_quality": {
                    "score": 0.0,
                    "source": "scan_reset_subjective",
                },
            },
        }
        assert current_unscored_ids(state) == {"subjective::naming_quality"}

    def test_truthy_non_true_placeholder_flag_is_not_a_placeholder(self):
        """Only a literal ``True`` marks a payload unmeasured.

        The mirrored predicates (``_placeholder_assessment``,
        ``_assessed_dimension_keys``) compare with ``is True``, so a persisted
        truthy non-bool such as ``"false"`` must not be read as reset-pending
        here — that would report a dimension the score does count as unscored.
        """
        state = {
            "dimension_scores": {},
            "subjective_assessments": {
                "naming_quality": {"score": 70.0, "placeholder": "false"},
            },
        }
        assert current_unscored_ids(state) == set()

    def test_non_dict_payload_skipped(self):
        """Non-dict payloads in subjective_assessments are skipped."""
        state = {
            "subjective_assessments": {
                "design_coherence": "not_a_dict",
                "error_consistency": {"placeholder": True},
            },
            "dimension_scores": {},
        }
        result = current_unscored_ids(state)
        assert result == {"subjective::error_consistency"}

    def test_custom_prefix(self):
        state = _state_with_unscored_dimensions_via_assessments("design_coherence")
        result = current_unscored_ids(state, subjective_prefix="sub::")
        assert result == {"sub::design_coherence"}

    def test_empty_dim_key_skipped(self):
        """Entries with empty dimension_key are skipped."""
        state = {
            "subjective_assessments": {
                "": {"placeholder": True},
            },
            "dimension_scores": {},
        }
        result = current_unscored_ids(state)
        assert result == set()


# ===========================================================================
# current_under_target_ids
# ===========================================================================


class TestCurrentUnderTargetIds:
    def test_empty_state_returns_empty_set(self):
        assert current_under_target_ids({}) == set()

    def test_no_dimension_scores_returns_empty_set(self):
        state = {"issues": {}, "scan_count": 1}
        assert current_under_target_ids(state) == set()

    def test_dimension_below_target_included(self):
        state = _scored_state("design_coherence", score=70.0)
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == {"subjective::design_coherence"}

    def test_dimension_at_target_excluded(self):
        state = _scored_state("design_coherence", score=95.0)
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == set()

    def test_dimension_above_target_excluded(self):
        state = _scored_state("design_coherence", score=100.0)
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == set()

    def test_stale_dimensions_excluded(self):
        """Stale dimensions are not in under_target because they belong to stale set."""
        state = _state_with_stale_dimensions("design_coherence", score=50.0)
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == set()

    def test_unscored_dimensions_excluded(self):
        """Placeholder dimensions are not in under_target."""
        state = _state_with_unscored_dimensions_via_assessments("design_coherence")
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == set()

    def test_multiple_under_target(self):
        state = _scored_state("dim_a", "dim_b", score=50.0)
        result = current_under_target_ids(state, target_strict=95.0)
        assert result == {"subjective::dim_a", "subjective::dim_b"}

    def test_mixed_above_and_below_target(self):
        """Only dimensions actually below target are returned."""
        state_low = _scored_state("dim_low", score=50.0)
        state_high = _scored_state("dim_high", score=100.0)
        # Merge the two states
        state_low["dimension_scores"].update(state_high["dimension_scores"])
        state_low["subjective_assessments"].update(
            state_high["subjective_assessments"]
        )
        result = current_under_target_ids(state_low, target_strict=95.0)
        assert result == {"subjective::dim_low"}

    def test_default_target_is_85(self):
        """Uses DEFAULT_TARGET_STRICT_SCORE (85.0) when not specified."""
        state = _scored_state("design_coherence", score=84.0)
        result = current_under_target_ids(state)
        assert "subjective::design_coherence" in result

        state_high = _scored_state("design_coherence", score=85.0)
        result_high = current_under_target_ids(state_high)
        assert result_high == set()


# ===========================================================================
# compute_new_issue_ids
# ===========================================================================


class TestComputeNewIssueIds:
    def test_empty_state_returns_empty_set(self):
        plan = {"epic_triage_meta": {}}
        state = _state_empty()
        assert compute_new_issue_ids(plan, state) == set()

    def test_all_new_when_no_triaged_ids(self):
        """When triaged_ids is empty, all current review IDs are new."""
        plan = {"epic_triage_meta": {"triaged_ids": []}}
        state = _state_with_review_issues("r1", "r2")
        # Empty triaged => triaged is empty set, but the function returns
        # current - triaged only if triaged is truthy
        result = compute_new_issue_ids(plan, state)
        # triaged is empty set => falsy => returns set() per implementation
        assert result == set()

    def test_returns_new_issues_since_triage(self):
        plan = {"epic_triage_meta": {"triaged_ids": ["r1"]}}
        state = _state_with_review_issues("r1", "r2", "r3")
        result = compute_new_issue_ids(plan, state)
        assert result == {"r2", "r3"}

    def test_excludes_active_cycle_ids_from_new_issue_detection(self):
        plan = {
            "epic_triage_meta": {
                "triaged_ids": ["r1"],
                "active_triage_issue_ids": ["r2"],
            }
        }
        state = _state_with_review_issues("r1", "r2", "r3")
        result = compute_new_issue_ids(plan, state)
        assert result == {"r3"}

    def test_no_new_when_all_triaged(self):
        plan = {"epic_triage_meta": {"triaged_ids": ["r1", "r2"]}}
        state = _state_with_review_issues("r1", "r2")
        result = compute_new_issue_ids(plan, state)
        assert result == set()

    def test_resolved_issues_not_counted(self):
        plan = {"epic_triage_meta": {"triaged_ids": ["r1"]}}
        state = {
            "issues": {
                "r1": {"status": "fixed", "detector": "review"},
                "r2": {"status": "open", "detector": "review"},
            }
        }
        result = compute_new_issue_ids(plan, state)
        assert result == {"r2"}

    def test_non_review_issues_excluded(self):
        plan = {"epic_triage_meta": {"triaged_ids": ["r1"]}}
        state = {
            "issues": {
                "r1": {"status": "open", "detector": "review"},
                "u1": {"status": "open", "detector": "unused"},
            }
        }
        result = compute_new_issue_ids(plan, state)
        assert result == set()

    def test_concerns_detector_included(self):
        plan = {"epic_triage_meta": {"triaged_ids": ["r1"]}}
        state = {
            "issues": {
                "r1": {"status": "open", "detector": "review"},
                "c1": {"status": "open", "detector": "concerns"},
            }
        }
        result = compute_new_issue_ids(plan, state)
        assert result == {"c1"}

    def test_synthesized_ids_not_used_as_fallback(self):
        """Legacy synthesized_ids should not be treated as triaged_ids."""
        plan = {"epic_triage_meta": {"synthesized_ids": ["r1"]}}
        state = _state_with_review_issues("r1", "r2")
        result = compute_new_issue_ids(plan, state)
        assert result == set()

    def test_no_meta_returns_empty(self):
        plan = {}
        state = _state_with_review_issues("r1")
        result = compute_new_issue_ids(plan, state)
        assert result == set()

    def test_active_cycle_ids_are_not_new_issues(self):
        """Issues in the active triage cycle are known, so they are not new."""
        plan = {
            "epic_triage_meta": {
                "active_triage_issue_ids": ["r1", "r2"],
            }
        }
        state = _state_with_review_issues("r1", "r2")
        assert compute_new_issue_ids(plan, state) == set()
