"""Direct coverage smoke tests for recently split helper modules."""

from __future__ import annotations

import amussis.engine.scorecard.dimensions as scorecard_dimensions
import amussis.app.output.scorecard_parts.theme as scorecard_theme
import amussis.engine._scoring.detection as scoring_detection
import amussis.engine._scoring.policy.core as scoring_policy
import amussis.engine._scoring.results.core as scoring_results
import amussis.engine._scoring.subjective.core as scoring_subjective
import amussis.engine._state.merge_history as merge_history
import amussis.engine._state.merge_issues as merge_issues
import amussis.engine._work_queue.ranking as work_queue_ranking
import amussis.engine._work_queue.synthetic as work_queue_synthetic
import amussis.intelligence.review.prepare_batches_builders as review_prepare_batches


def test_prepare_scorecard_dimensions_keeps_only_assessed_dimensions():
    """Zero-score dimensions with no issues or checks are dropped."""
    dimensions = scorecard_dimensions.prepare_scorecard_dimensions(
        {
            "dimension_scores": {
                "Naming quality": {"score": 80, "issues": 3, "checks": 5},
                "Unused": {"score": 0, "issues": 0, "checks": 0},
            }
        }
    )

    assert dimensions == [
        ("Naming quality", {"score": 80, "issues": 3, "checks": 5})
    ]


def test_build_investigation_batches_emits_one_batch_per_holistic_dimension():
    batches = review_prepare_batches.build_investigation_batches({}, object())

    names = [batch["name"] for batch in batches]
    assert "cross_module_architecture" in names
    assert "naming_quality" in names
    for batch in batches:
        assert batch["dimensions"] == [batch["name"]]
        assert batch["persona"]


def test_detector_pass_rate_counts_failures_against_potential():
    issues = {
        "a": {"detector": "smells", "status": "open"},
        "b": {"detector": "smells", "status": "open"},
    }

    assert scoring_detection.detector_pass_rate("smells", issues, 4) == (0.75, 2, 1.0)
    assert scoring_detection.detector_pass_rate("smells", {}, 0) == (1.0, 0, 0.0)


def test_compute_score_bundle_reports_perfect_when_nothing_was_assessed():
    """An empty inventory is the documented empty-pool rule: 100, not 0.

    The bundle used to back-fill the subjective pool with twenty 0.0
    placeholders at full weight, capping any unreviewed project at the
    mechanical fraction and reading 0.0 for a wholly empty inventory.
    Placeholders now carry zero weight at the source, so the bundle agrees
    with the persisted path and with ``compute_health_score({})``.
    """
    bundle = scoring_results.compute_score_bundle({}, {})

    assert bundle.overall_score == 100.0
    assert bundle.strict_score == 100.0
    assert bundle.objective_score == 100.0
    assert bundle.verified_strict_score == 100.0


def test_append_subjective_dimensions_marks_every_dimension_as_placeholder():
    results: dict = {}

    scoring_subjective.append_subjective_dimensions(
        results, {}, {}, lambda _issue: False
    )

    assert len(results) == 20
    naming = results["Naming quality"]
    assert naming["score"] == 0.0
    assert naming["detectors"]["subjective_assessment"]["placeholder"] is True
    assert naming["detectors"]["subjective_assessment"]["dimension_key"] == "naming_quality"


def test_upsert_issues_records_new_issues_and_returns_counts():
    existing: dict = {}
    issue = {
        "id": "unused::a.py::os",
        "detector": "unused",
        "file": "a.py",
        "status": "open",
        "tier": 1,
        "confidence": "high",
        "summary": "Unused imports: os",
        "detail": {"line": 1},
    }

    new_ids, new_count, reopened, by_detector, ignored, detectors = (
        merge_issues.upsert_issues(existing, [issue], [], "2026-01-01T00:00:00Z", lang="python")
    )

    assert new_ids == {"unused::a.py::os"}
    assert new_count == 1
    assert reopened == 0
    assert by_detector == {"unused": 1}
    assert ignored == 0
    assert detectors == {"unused"}
    assert existing["unused::a.py::os"]["status"] == "open"


def test_verify_disappeared_leaves_unsuspected_detectors_alone():
    existing = {
        "a": {
            "id": "a",
            "detector": "smells",
            "file": "a.py",
            "status": "open",
            "tier": 1,
            "confidence": "high",
            "summary": "s",
            # Owning lang named explicitly: lang-scoped merges skip
            # lang-less records as other-language work.
            "lang": "python",
        }
    }

    resolved, reopened, ignored, affected = merge_issues.verify_disappeared(
        existing, set(), set(), "T", lang="python", scan_path="/tmp"
    )

    assert (resolved, reopened, ignored, affected) == (0, 0, 0, set())
    assert existing["a"]["status"] == "open"


def test_build_merge_diff_reports_the_scan_delta():
    diff = merge_history._build_merge_diff(
        new_count=1,
        auto_resolved=0,
        reopened_count=0,
        current_ids={"a"},
        suspect_detectors=set(),
        chronic_reopeners=[],
        skipped_other_lang=0,
        resolved_out_of_scope=0,
        ignored_count=0,
        ignore_pattern_count=0,
        raw_issues=1,
        suppressed_pct=0.0,
    )

    assert diff["new"] == 1
    assert diff["auto_resolved"] == 0
    assert diff["total_current"] == 1
    assert diff["raw_issues"] == 1


def test_append_scan_history_records_the_diff_on_the_state():
    state: dict = {}

    merge_history._append_scan_history(
        state,
        now="T",
        lang="python",
        new_count=2,
        auto_resolved=1,
        ignored_count=0,
        raw_issues=3,
        suppressed_pct=0.0,
        ignore_pattern_count=0,
    )

    entry = state["scan_history"][-1]
    assert entry["timestamp"] == "T"
    assert entry["lang"] == "python"
    assert entry["diff_new"] == 2
    assert entry["diff_resolved"] == 1


def test_build_subjective_items_returns_nothing_without_dimension_scores():
    assert work_queue_synthetic.build_subjective_items({}, {}) == []


def test_subjective_dimension_aliases_cover_snake_and_spaced_forms():
    assert work_queue_synthetic._subjective_dimension_aliases("Naming Quality") == {
        "naming_quality",
        "naming quality",
    }


def test_merge_potentials_sums_across_langs():
    """merge_potentials sums detector counts across language partitions."""
    potentials = {
        "python": {"smells": 10, "unused": 5},
        "typescript": {"smells": 20, "deps": 3},
    }
    merged = scoring_detection.merge_potentials(potentials)
    assert merged["smells"] == 30
    assert merged["unused"] == 5
    assert merged["deps"] == 3


def test_merge_potentials_empty():
    """merge_potentials returns empty dict for empty input."""
    assert scoring_detection.merge_potentials({}) == {}


def test_item_sort_key_confidence_ordering():
    """item_sort_key orders by confidence (high before low)."""
    hi_item = {"tier": 1, "confidence": "high", "id": "a"}
    lo_item = {"tier": 3, "confidence": "low", "id": "b"}
    assert work_queue_ranking.item_sort_key(hi_item) < work_queue_ranking.item_sort_key(
        lo_item
    )


def test_item_sort_key_review_uses_confidence():
    """Review issues sort by confidence like mechanical issues."""
    review = {
        "is_review": True,
        "review_weight": 1.0,
        "tier": 2,
        "confidence": "low",
        "id": "r1",
    }
    mech = {"tier": 1, "confidence": "high", "id": "a"}
    assert work_queue_ranking.item_sort_key(mech) < work_queue_ranking.item_sort_key(
        review
    )


def test_item_sort_key_judgment_beats_non_judgment_items():
    """Judgment findings lead non-judgment detectors regardless of impact."""
    judgment = {
        "detector": "smells",
        "confidence": "high",
        "estimated_impact": 0.0,
        "id": "smells::src/app.py::eval_exec",
    }
    trivia = {
        "detector": "satd",
        "confidence": "high",
        "estimated_impact": 1.0,
        "id": "satd::src/trivia.py",
    }
    assert work_queue_ranking.item_sort_key(judgment) < work_queue_ranking.item_sort_key(
        trivia
    )


def test_item_sort_key_mixed_subjective_and_judgment_ties_sort():
    """Exact subjective/judgment ties sort without a tuple-type crash."""
    judgment = {
        "detector": "smells",
        "confidence": "high",
        "estimated_impact": 0.0,
        "id": "smells::src/app.py::eval_exec",
    }
    subjective = {
        "is_subjective": True,
        "estimated_impact": 0.0,
        "subjective_score": 0.0,
        "id": "subjective::src/app.py",
    }
    ordered = sorted(
        [subjective, judgment], key=work_queue_ranking.item_sort_key
    )
    assert [item["id"] for item in ordered] == [
        "smells::src/app.py::eval_exec",
        "subjective::src/app.py",
    ]


def test_group_queue_items_by_detector():
    """group_queue_items groups items by detector field."""
    items = [
        {"detector": "smells", "file": "a.py"},
        {"detector": "smells", "file": "b.py"},
        {"detector": "unused", "file": "c.py"},
    ]
    grouped = work_queue_ranking.group_queue_items(items, "detector")
    assert len(grouped["smells"]) == 2
    assert len(grouped["unused"]) == 1


def test_scoring_policy_dimensions_non_empty():
    """DIMENSIONS list has real entries with required fields."""
    assert len(scoring_policy.DIMENSIONS) > 0
    first = scoring_policy.DIMENSIONS[0]
    assert hasattr(first, "name")
    assert hasattr(first, "tier")
    assert hasattr(first, "detectors")


def test_scorecard_theme_score_color():
    """score_color returns a color tuple for any score value."""
    color = scorecard_theme.score_color(0.0)
    assert isinstance(color, tuple) and len(color) == 3
    color_high = scorecard_theme.score_color(100.0)
    assert isinstance(color_high, tuple) and len(color_high) == 3

def test_scorecard_theme_fmt_score_uses_display_rounding():
    """The scorecard shows the same number `status` prints.

    ``99.96`` formatted raw drew a perfect 100 into a panel that outlives the
    run, which is the one score nobody investigates.
    """
    assert scorecard_theme.fmt_score(99.96) == "99.9"
    assert scorecard_theme.fmt_score(99.94) == "99.9"
    assert scorecard_theme.fmt_score(100.0) == "100"
    assert scorecard_theme.fmt_score(0.0) == "0"
    assert scorecard_theme.fmt_score(None) == "n/a"
    assert scorecard_theme.fmt_score(85.0) == "85"
