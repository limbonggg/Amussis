"""Tests for shared queue selection in amussis.work_queue."""

from __future__ import annotations

from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.core import build_work_queue as _build_work_queue


def build_work_queue(state, **kwargs):
    return _build_work_queue(state, options=QueueBuildOptions(**kwargs))


def _issue(
    fid: str,
    *,
    detector: str = "smells",
    file: str = "src/a.py",
    tier: int = 3,
    confidence: str = "medium",
    status: str = "open",
    detail: dict | None = None,
) -> dict:
    return {
        "id": fid,
        "detector": detector,
        "file": file,
        "tier": tier,
        "confidence": confidence,
        "summary": fid,
        "status": status,
        "detail": detail or {},
    }


def _state(issues: list[dict], *, dimension_scores: dict | None = None) -> dict:
    work_items = {f["id"]: f for f in issues}
    scores = dict(dimension_scores or {})
    assessments: dict = {}
    from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES

    key_by_display = {v.lower(): k for k, v in DISPLAY_NAMES.items()}
    for display, entry in scores.items():
        entry.setdefault(
            "detectors",
            {"subjective_assessment": {"dimension_key": key_by_display.get(display.lower(), display)}},
        )
        dim_key = entry["detectors"]["subjective_assessment"].get("dimension_key", display)
        if entry.get("stale"):
            assessments[dim_key] = {
                "score": entry.get("score", 0),
                "needs_review_refresh": True,
                "refresh_reason": "mechanical_issues_changed",
                "stale_since": "2025-01-01T00:00:00+00:00",
            }
    state = {
        "work_items": work_items,
        "issues": work_items,
        "dimension_scores": scores,
        "scan_history": [{"timestamp": "2025-01-01T00:00:00+00:00"}],
    }
    if assessments:
        state["subjective_assessments"] = assessments
    return state


def test_review_issue_uses_natural_tier():
    review = _issue(
        "review::src/a.py::naming",
        detector="review",
        tier=2,
        detail={"dimension": "naming_quality"},
    )
    state = _state(
        [review],
        dimension_scores={
            "Naming quality": {"score": 99.0, "strict": 99.0, "failing": 1}
        },
    )

    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=95
    )
    by_id = {item["id"]: item for item in queue["items"] if item["kind"] == "issue"}
    assert "review::src/a.py::naming" in by_id
    assert by_id["review::src/a.py::naming"]["tier"] == 2


def test_review_items_postflight_when_objective_exists():
    urgent = _issue(
        "security::src/a.py::x", detector="security", tier=1, confidence="high"
    )
    review = _issue(
        "review::src/a.py::naming",
        detector="review",
        tier=2,
        confidence="high",
        detail={"dimension": "naming_quality"},
    )
    state = _state(
        [urgent, review],
        dimension_scores={
            "Naming quality": {"score": 92.0, "strict": 92.0, "failing": 2}
        },
    )

    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "security::src/a.py::x" in ids
    assert "review::src/a.py::naming" not in ids


def test_review_items_sort_by_issue_weight_within_tier():
    standard = _issue(
        "review::src/a.py::naming",
        detector="review",
        tier=2,
        confidence="high",
        detail={"dimension": "naming_quality"},
    )
    holistic = _issue(
        "review::src/a.py::logic",
        detector="review",
        tier=2,
        confidence="high",
        detail={"dimension": "logic_clarity", "holistic": True},
    )
    state = _state(
        [standard, holistic],
        dimension_scores={
            "Naming quality": {"score": 99.0, "strict": 99.0, "failing": 2},
            "Logic clarity": {"score": 98.0, "strict": 98.0, "failing": 3},
        },
    )

    queue = build_work_queue(
        state, count=None, include_subjective=False, subjective_threshold=95
    )
    assert [item["id"] for item in queue["items"][:2]] == [
        "review::src/a.py::logic",
        "review::src/a.py::naming",
    ]
    assert all(
        item.get("detector") != "subjective_review" for item in queue["items"]
    )


def test_queue_contains_mechanical_and_synthetic_subjective_items():
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {"score": 94.0, "strict": 94.0, "failing": 2, "stale": True},
            "Logic clarity": {"score": 100.0, "strict": 100.0, "failing": 0},
        },
    )

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = {item["id"] for item in queue["items"]}
    assert "subjective_review::.::naming_quality" in ids


def test_subjective_items_do_not_starve_objective_queue_head():
    """Non-initial subjective items are excluded when objective backlog exists."""
    review = _issue(
        "review::.::holistic::naming_quality::abc12345",
        detector="review",
        tier=3,
        detail={"holistic": True, "dimension": "naming_quality"},
    )
    state = _state(
        [
            _issue("security::src/a.py::x", detector="security", tier=1, confidence="high"),
            _issue("smells::src/a.py::y", detector="smells", tier=2, confidence="medium"),
            review,
        ],
        dimension_scores={
            "Naming quality": {"score": 92.0, "strict": 92.0, "failing": 3},
        },
    )

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = [item["id"] for item in queue["items"]]
    assert "security::src/a.py::x" in ids
    assert not any(item_id.startswith("subjective::") for item_id in ids)


def test_impact_sort_with_count_limit():
    """With count=1 and no dimension scores, tiebreakers apply: high
    confidence mechanical leads."""
    state = _state(
        [
            _issue("security::src/a.py::x", detector="security", tier=1, confidence="high"),
        ],
        dimension_scores={
            "Naming quality": {"score": 80.0, "strict": 80.0, "failing": 5},
        },
    )

    queue = build_work_queue(state, count=1, include_subjective=True)
    assert queue["items"][0]["id"] == "security::src/a.py::x"


def test_explain_payload_added_when_requested():
    state = _state(
        [
            _issue(
                "smells::src/a.py::x", tier=3, confidence="medium", detail={"count": 7}
            )
        ]
    )

    queue = build_work_queue(state, count=None, explain=True)
    item = queue["items"][0]
    assert "explain" in item
    assert item["explain"]["ranking_factors"] == [
        "judgment preference asc",
        "estimated_impact desc",
        "confidence asc",
        "count desc",
        "id asc",
    ]
    assert "estimated_impact" in item["explain"]


def test_subjective_items_respect_target_threshold():
    """Threshold gates under-target requests; stale dims always owe one."""
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {"score": 94.0, "strict": 94.0, "failing": 2},
            "AI generated debt": {"score": 96.0, "strict": 96.0, "failing": 1},
        },
    )

    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=95
    )
    ids = {item["id"] for item in queue["items"]}
    assert "subjective_review::.::naming_quality" in ids
    assert "subjective_review::.::ai_generated_debt" not in ids


def test_subjective_item_uses_show_review_when_matching_review_issues_exist():
    review = _issue(
        "review::.::holistic::mid_level_elegance::split",
        detector="review",
        tier=3,
        detail={"holistic": True, "dimension": "mid_level_elegance"},
    )
    state = _state(
        [review],
        dimension_scores={
            "Mid elegance": {"score": 70.0, "strict": 70.0, "failing": 1},
        },
    )

    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=95
    )
    ids = [item["id"] for item in queue["items"]]
    assert "subjective_review::.::mid_level_elegance" in ids
    assert all(entry["kind"] == "issue" for entry in queue["items"])


def test_stale_subjective_item_uses_show_review_when_matching_review_issues_exist():
    review = _issue(
        "review::.::holistic::initialization_coupling::abc12345",
        detector="review",
        tier=3,
        detail={"holistic": True, "dimension": "initialization_coupling"},
    )
    state = _state(
        [review],
        dimension_scores={
            "Init coupling": {
                "score": 42.2,
                "strict": 42.2,
                "failing": 1,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "initialization_coupling",
                    }
                },
            },
        },
    )
    state["subjective_assessments"] = {
        "initialization_coupling": {
            "score": 42.2,
            "needs_review_refresh": True,
            "stale_since": "2026-01-01T00:00:00+00:00",
        }
    }

    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=95
    )
    ids = [item["id"] for item in queue["items"]]
    assert "subjective_review::.::initialization_coupling" in ids
    assert all(entry["kind"] == "issue" for entry in queue["items"])


def test_unassessed_subjective_item_points_to_holistic_refresh():
    state = _state(
        [],
        dimension_scores={
            "High elegance": {"score": 0.0, "strict": 0.0, "failing": 0},
        },
    )

    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=95
    )
    subj = next(
        item for item in queue["items"] if item["detector"] == "subjective_review"
    )
    assert subj["id"] == "subjective_review::.::high_level_elegance"
    assert "amussis review --prepare" in subj["summary"]


def test_subjective_review_issue_points_to_review_triage():
    coverage = _issue(
        "subjective_review::.::naming_quality",
        detector="subjective_review",
        file=".",
        tier=4,
        detail={"reason": "unassessed", "dimension": "naming_quality"},
    )
    state = _state([coverage])

    excluded = build_work_queue(state, count=None, include_subjective=False)
    assert excluded["items"] == []

    queue = build_work_queue(state, count=None, include_subjective=True)
    item = queue["items"][0]
    assert item["primary_command"] == "amussis review --prepare --dimensions naming_quality"


def test_subjective_review_issue_is_marked_subjective():
    issue = _issue(
        "subjective_review::.::naming_quality",
        detector="subjective_review",
        detail={"dimension": "naming_quality"},
    )
    excluded = build_work_queue(_state([issue]), count=None, include_subjective=False)
    assert excluded["items"] == []

    queue = build_work_queue(_state([issue]), count=None, include_subjective=True)
    by_id = {item["id"]: item for item in queue["items"]}
    assert by_id[issue["id"]]["is_subjective"] is True


def test_holistic_subjective_review_issue_points_to_holistic_refresh():
    holistic = _issue(
        "subjective_review::.::holistic_unreviewed",
        detector="subjective_review",
        file=".",
        tier=4,
        detail={"reason": "unreviewed"},
    )
    state = _state([holistic])

    excluded = build_work_queue(state, count=None, include_subjective=False)
    assert excluded["items"] == []

    queue = build_work_queue(state, count=None, include_subjective=True)
    item = queue["items"][0]
    assert item["primary_command"] == "amussis review --prepare"


def test_queue_build_options_defaults():
    opts = QueueBuildOptions()
    assert opts.count == 1
    from amussis.engine._work_queue.models import _SCAN_PATH_FROM_STATE
    assert opts.scan_path is _SCAN_PATH_FROM_STATE
    assert opts.scope is None
    assert opts.status == "open"
    assert opts.include_subjective is True
    assert opts.subjective_threshold is None
    assert opts.chronic is False
    assert opts.explain is False


def test_invalid_status_raises_value_error():
    import pytest

    state = _state([_issue("a")])
    with pytest.raises(ValueError, match="Unsupported status filter"):
        build_work_queue(state, status="bogus")


def test_legacy_string_detail_does_not_crash_queue_build():
    """Queue building should tolerate issues whose detail is a plain string."""
    weird = _issue("responsibility_cohesion::src/a.py::legacy", detector="smells")
    weird["detail"] = "Clusters: alpha, beta"

    state = _state(
        [weird],
        dimension_scores={
            "Naming quality": {"score": 92.0, "strict": 92.0, "failing": 1}
        },
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = [item["id"] for item in queue["items"]]
    assert "responsibility_cohesion::src/a.py::legacy" in ids


def test_subjective_threshold_clamped_to_valid_range():
    """Threshold values outside [0, 100] are clamped, not rejected."""
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {"score": 50.0, "strict": 50.0, "failing": 1},
        },
    )
    queue = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=-10
    )
    subj_items = [item for item in queue["items"] if item.get("detector") == "subjective_review"]
    assert subj_items == []

    queue2 = build_work_queue(
        state, count=None, include_subjective=True, subjective_threshold=200
    )
    subj_items2 = [item for item in queue2["items"] if item.get("detector") == "subjective_review"]
    assert len(subj_items2) >= 1


def test_count_limits_returned_items():
    state = _state(
        [
            _issue("a", detector="unused", tier=2, confidence="high"),
            _issue("b", detector="unused", tier=2, confidence="medium"),
            _issue("c", detector="unused", tier=2, confidence="low"),
        ]
    )

    queue = build_work_queue(state, count=2, include_subjective=False)
    assert len(queue["items"]) == 2
    assert queue["total"] == 3


def test_count_none_returns_all_items():
    state = _state(
        [_issue("a", tier=2), _issue("b", tier=3), _issue("c", tier=4)]
    )

    queue = build_work_queue(state, count=None, include_subjective=False)
    assert len(queue["items"]) == 3
    assert queue["total"] == 3


def test_default_count_is_1():
    state = _state(
        [_issue("a", tier=2), _issue("b", tier=3)]
    )

    queue = build_work_queue(state, include_subjective=False)
    assert len(queue["items"]) == 1


def test_empty_state_returns_empty_queue():
    queue = build_work_queue({}, count=None, include_subjective=False)
    assert queue["items"] == []
    assert queue["total"] == 0


def test_grouped_output_groups_by_item():
    state = _state(
        [
            _issue("a", file="src/a.py"),
            _issue("b", file="src/b.py"),
        ]
    )

    queue = build_work_queue(state, count=None, include_subjective=False)
    grouped = queue["grouped"]
    assert list(grouped) == ["items"]
    assert grouped["items"] == queue["items"]
    assert [item["id"] for item in grouped["items"]] == ["a", "b"]


def test_status_filter_fixed():
    state = _state(
        [
            _issue("open_one", status="open"),
            _issue("fixed_one", status="fixed"),
        ]
    )

    queue = build_work_queue(state, status="fixed", count=None, include_subjective=False)
    assert all(item["status"] == "fixed" for item in queue["items"])
    assert len(queue["items"]) == 1


def test_status_filter_all():
    state = _state(
        [
            _issue("open_one", status="open"),
            _issue("fixed_one", status="fixed"),
        ]
    )

    queue = build_work_queue(state, status="all", count=None, include_subjective=False)
    assert len(queue["items"]) == 2


def test_chronic_mode_filters_reopened_issues():
    issues = [
        {**_issue("chronic_one"), "reopen_count": 3},
        {**_issue("normal_one"), "reopen_count": 0},
        {**_issue("once_reopened"), "reopen_count": 1},
    ]
    state = _state(issues)

    queue = build_work_queue(state, chronic=True, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "chronic_one" in ids
    assert "normal_one" not in ids
    assert "once_reopened" not in ids


def test_chronic_mode_excludes_subjective_items():
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {"score": 50.0, "strict": 50.0, "failing": 1},
        },
    )

    queue = build_work_queue(
        state, chronic=True, count=None, include_subjective=True
    )
    subj_items = [item for item in queue["items"] if item.get("detector") == "subjective_review"]
    assert subj_items == []


def test_stale_subjective_gated_when_objective_backlog_exists():
    """Stale subjective items are suppressed while objective backlog exists."""
    objective_issues = [
        _issue(f"smells::src/{c}.py::x", detector="smells", tier=3)
        for c in "abcd"
    ]
    state = _state(
        objective_issues,
        dimension_scores={
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
        },
    )
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 70.0,
            "needs_review_refresh": True,
            "stale_since": "2026-01-01T00:00:00+00:00",
        }
    }

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = [item["id"] for item in queue["items"]]
    subj_ids = [i for i in ids if i.startswith("subjective_review::")]

    assert len(subj_ids) == 0
    assert len(ids) == 4


def test_stale_subjective_appear_when_no_objective_backlog():
    """Stale subjective items surface when no objective issues remain."""
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
        },
    )
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 70.0,
            "needs_review_refresh": True,
            "stale_since": "2026-01-01T00:00:00+00:00",
        }
    }

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = [item["id"] for item in queue["items"]]
    subj_ids = [i for i in ids if i.startswith("subjective_review::")]

    assert len(subj_ids) == 1
    assert "subjective_review::.::naming_quality" in ids


def test_under_target_subjective_appear_when_no_objective_backlog():
    """Current below-target dimensions surface alongside stale review work."""
    state = _state(
        [],
        dimension_scores={
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
            "Design coherence": {
                "score": 68.0,
                "strict": 68.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "design_coherence"},
                },
                "stale": True,
            },
        },
    )
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 70.0,
            "needs_review_refresh": False,
        },
        "design_coherence": {
            "score": 68.0,
            "needs_review_refresh": True,
            "stale_since": "2026-01-01T00:00:00+00:00",
        },
    }

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = {item["id"] for item in queue["items"]}

    assert all(fid.startswith("subjective_review::") for fid in ids)


def test_unassessed_subjective_visible_with_objective_backlog():
    """When initial reviews exist, only they are shown — objective items hidden.

    Initial reviews are the first phase: scan → review → score → plan.
    Objective work becomes visible only after initial reviews are done.
    """
    objective_issues = [
        _issue(f"smells::src/{c}.py::x", detector="smells", tier=3)
        for c in "abcd"
    ]
    state = _state(
        objective_issues,
        dimension_scores={
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": True,
                    },
                },
            },
        },
    )
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 0.0,
            "placeholder": True,
        }
    }

    queue = build_work_queue(state, count=None, include_subjective=True)
    ids = [item["id"] for item in queue["items"]]
    subj_ids = [i for i in ids if i.startswith("subjective_review::")]

    assert len(subj_ids) == 1
    assert "subjective_review::.::naming_quality" in ids
    assert len(ids) == 1


def test_high_impact_subjective_before_low_impact_mechanical():
    """A subjective dimension with high headroom sorts before a mechanical
    issue in a near-perfect dimension.

    A dimension's per-point value is its coverage-scaled share,
    so the fixture uses High elegance (weight 22/123) rather than the
    weight-2 naming nudge, whose ~1.2% share no longer outranks even a
    small mechanical issue — that is the intended coverage-scaled behavior.
    """
    from amussis.engine._work_queue.ranking import enrich_with_impact, item_sort_key

    subj_item = {
        "id": "subjective_review::.::high_level_elegance",
        "kind": "issue",
        "detector": "subjective_review",
        "detail": {"dimension": "high_level_elegance", "strict_score": 43.0},
        "confidence": "medium",
    }
    mech_item = {
        "id": "smells::src/a.py::x",
        "kind": "issue",
        "detector": "smells",
        "confidence": "high",
        "detail": {"count": 1},
    }

    dimension_scores = {
        "High elegance": {
            "score": 43.0,
            "strict": 43.0,
            "failing": 3,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": "high_level_elegance",
                    "configured_weight": 22.0,
                },
            },
        },
        "Code quality": {
            "score": 97.0,
            "strict": 97.0,
            "checks": 200,
            "failing": 1,
            "detectors": {
                "smells": {"weighted_failures": 1, "potential": 200},
            },
        },
    }

    enrich_with_impact([subj_item, mech_item], dimension_scores)

    assert subj_item["estimated_impact"] > mech_item["estimated_impact"]
    assert item_sort_key(subj_item) < item_sort_key(mech_item)


def test_impact_fallback_when_no_dimension_scores():
    """When no dimension_scores exist, all items get impact 0.0 and
    tiebreakers provide default ordering."""
    from amussis.engine._work_queue.ranking import enrich_with_impact, item_sort_key

    items = [
        {
            "id": "smells::src/a.py::x",
            "kind": "issue",
            "detector": "smells",
            "confidence": "high",
            "detail": {"count": 5},
        },
        {
            "id": "smells::src/b.py::y",
            "kind": "issue",
            "detector": "smells",
            "confidence": "medium",
            "detail": {"count": 2},
        },
    ]

    enrich_with_impact(items, {})

    assert all(item["estimated_impact"] == 0.0 for item in items)
    assert item_sort_key(items[0]) < item_sort_key(items[1])


def test_low_confidence_props_excluded_from_queue():
    """Low-confidence issues from detectors with standalone_threshold are filtered."""
    state = _state(
        [_issue("props::src/a.tsx::big", detector="props", confidence="low")]
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    assert len(queue["items"]) == 0


def test_medium_confidence_props_included_in_queue():
    """Medium-confidence issues pass the standalone_threshold='medium' check."""
    state = _state(
        [_issue("props::src/a.tsx::big", detector="props", confidence="medium")]
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "props::src/a.tsx::big" in ids


def test_high_confidence_always_passes():
    """High-confidence issues always pass any standalone threshold."""
    state = _state(
        [_issue("props::src/a.tsx::huge", detector="props", confidence="high")]
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "props::src/a.tsx::huge" in ids


def test_detector_without_threshold_unaffected():
    """Detectors without standalone_threshold (e.g. unused) pass at any confidence."""
    state = _state(
        [_issue("unused::src/a.py::x", detector="unused", confidence="low")]
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "unused::src/a.py::x" in ids


def test_evidence_only_issue_still_in_state():
    """Evidence-only issues are filtered from queue but remain in state (scoring intact)."""
    issues = [_issue("props::src/a.tsx::big", detector="props", confidence="low")]
    state = _state(issues)
    assert "props::src/a.tsx::big" in state["work_items"]
    queue = build_work_queue(state, count=None, include_subjective=False)
    assert len(queue["items"]) == 0


def test_evidence_only_items_dont_block_subjective():
    """Evidence-only items (filtered before lifecycle) don't block subjective items.

    The lifecycle filter operates on the actual queue contents after all prior
    filters. If evidence-only items are the only objective issues and they get
    filtered out, subjective items surface because nothing objective remains.
    """
    issues = [
        _issue(f"smells::src/{c}.py::x", detector="smells", confidence="low")
        for c in "abcd"
    ]
    state = _state(
        issues,
        dimension_scores={
            "Naming quality": {"score": 70.0, "strict": 70.0, "failing": 1, "stale": True},
        },
    )

    queue = build_work_queue(state, count=None, include_subjective=True)
    subj_ids = [
        item["id"] for item in queue["items"]
        if item.get("detector") == "subjective_review"
    ]
    assert len(subj_ids) == 1


def test_low_impact_items_preserved_in_queue():
    """All open issues remain in queue regardless of impact score.

    The impact floor was removed — triage/skip is the authority on what matters.
    """
    state = _state(
        [_issue("unused::src/a.py::x", detector="unused", confidence="high")],
        dimension_scores={
            "Code quality": {"score": 99.99, "strict": 99.99, "checks": 10000, "failing": 1},
        },
    )
    queue = build_work_queue(state, count=None, include_subjective=False)
    ids = {item["id"] for item in queue["items"]}
    assert "unused::src/a.py::x" in ids


def test_registry_standalone_threshold_count():
    """The medium standalone-threshold registry matches the current catalog."""
    from amussis.base.registry import DETECTORS

    threshold_detectors = [
        name for name, meta in DETECTORS.items()
        if meta.standalone_threshold == "medium"
    ]
    assert sorted(threshold_detectors) == sorted([
        "dict_keys",
        "dupes",
        "naming",
        "nextjs",
        "patterns",
        "props",
        "react",
        "rust_api_convention",
        "rust_async_locking",
        "rust_drop_safety",
        "rust_error_boundary",
        "rust_future_proofing",
        "rust_thread_safety",
        "smells",
    ])
