"""Narrative/report formatting: singular counts and never-round-to-100 scores."""

from __future__ import annotations

from amussis.app.commands.helpers.subjective import (
    _strict_cell,
    _subjective_summary_parts,
)
from amussis.intelligence.narrative.action_engine import compute_actions
from amussis.intelligence.narrative.action_engine_routing import (
    _annotate_with_clusters,
)
from amussis.intelligence.narrative.action_models import ActionContext
from amussis.intelligence.narrative.headline import compute_headline
from amussis.intelligence.narrative.reminders_rules_primary import (
    _auto_fixer_reminder,
    _zone_classification_reminder,
)
from amussis.intelligence.narrative.signals import (
    compute_risk_flags,
    compute_strict_target,
)


def _headline(**overrides):
    kwargs = {
        "phase": "first_scan",
        "dimensions": {},
        "debt": {"overall_gap": 0},
        "milestone": None,
        "diff": None,
        "obj_strict": 50.0,
        "obj_score": 50.0,
        "stats": {"open": 1},
        "history": [],
    }
    kwargs.update(overrides)
    return compute_headline(**kwargs)


def test_first_scan_singular_issue_and_dimension() -> None:
    result = _headline(stats={"open": 1}, open_dimension_count=1)

    assert result == "First scan complete. 1 open issue; 1 dimension affected."


def test_middle_grind_singular_issue() -> None:
    result = _headline(phase="middle_grind", stats={"open": 1})

    assert result == "1 issue open. Run `amussis next` for the highest-priority item."


def test_biggest_lever_singular_item() -> None:
    result = _headline(
        phase="early_momentum",
        dimensions={
            "lowest_dimensions": [
                {"name": "Naming", "failing": 1, "impact": 5, "strict": 70}
            ]
        },
    )

    assert result == "Naming is your biggest lever: 1 item → +5 pts"


def test_risk_flags_singular_wontfix_issue() -> None:
    flags = compute_risk_flags({}, {"wontfix_count": 1, "overall_gap": 0.0})
    message = next(
        flag["message"] for flag in flags if flag["type"] == "wontfix_gap"
    )

    assert message == "Strict/lenient gap is 0.0 pts with 1 wontfix issue"


def test_strict_target_never_rounds_an_imperfect_score_to_100() -> None:
    assert compute_strict_target(99.96, None)["current"] == 99.9
    assert compute_strict_target(100.0, None)["current"] == 100.0


def test_scan_report_strict_cell_never_rounds_an_imperfect_score_to_100() -> None:
    assert _strict_cell(99.96) == "99.9%"
    assert _strict_cell(100.0) == "100.0%"
    assert _strict_cell(None) == "n/a"


def test_subjective_coverage_singular_assessment_request() -> None:
    parts = _subjective_summary_parts(
        low_assessed=[],
        unassessed=[],
        stale_count=0,
        coverage_global=1,
        threshold_label="75",
    )

    assert parts == ["1 assessment request needs review"]


def test_subjective_coverage_plural_assessment_requests() -> None:
    parts = _subjective_summary_parts(
        low_assessed=[],
        unassessed=[],
        stale_count=0,
        coverage_global=20,
        threshold_label="75",
    )

    assert parts == ["20 assessment requests need review"]


def test_manual_fix_action_singular_issue() -> None:
    actions = compute_actions(
        ActionContext(
            by_detector={"unused": 1},
            dimension_scores={},
            state={},
            debt={},
            lang="python",
        )
    )
    action = next(a for a in actions if a.get("detector") == "unused")

    assert action["description"].startswith("1 unused issue — ")


def test_cluster_annotation_singular_issue_and_cluster() -> None:
    actions = [
        {
            "type": "manual_fix",
            "detector": "complexity",
            "count": 1,
            "description": "1 complexity issues — inspect",
            "command": "amussis next",
        }
    ]
    clusters = {"alpha": {"auto": True, "cluster_key": "a::complexity::b"}}

    _annotate_with_clusters(actions, clusters)

    assert actions[0]["description"] == "1 complexity issue in 1 cluster — run `amussis next`"


def test_auto_fixer_reminder_singular() -> None:
    reminders = _auto_fixer_reminder(
        [{"type": "auto_fix", "count": 1, "command": "amussis autofix x --dry-run"}]
    )

    assert reminders[0]["message"].startswith("1 issue is auto-fixable.")


def test_zone_classification_singular_file() -> None:
    reminders = _zone_classification_reminder({"zone_distribution": {"test": 1}})

    assert reminders[0]["message"].startswith("1 of 1 file classified as non-production")
