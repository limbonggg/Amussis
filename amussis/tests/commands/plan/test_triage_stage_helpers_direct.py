"""Direct coverage tests for triage stage helper utilities."""

from __future__ import annotations

import amussis.app.commands.plan.triage.stages.flow_helpers as flow_stage_helpers_mod
import amussis.engine._plan.triage.stages.helpers as stage_helpers_mod
from amussis.engine._plan.triage.stage_queue import inject_triage_stages
from amussis.engine._plan.schema.constants import TRIAGE_STAGE_IDS


def test_unenriched_clusters_flags_missing_requirements() -> None:
    plan = {
        "clusters": {
            "auto_cluster": {
                "auto": True,
                "issue_ids": ["review::auto"],
                "description": "ignored",
                "action_steps": ["ignored"],
            },
            "empty_cluster": {
                "auto": False,
                "issue_ids": [],
            },
            "needs_everything": {
                "auto": False,
                "issue_ids": ["review::a", "review::b"],
            },
            "large_has_steps": {
                "auto": False,
                "issue_ids": ["r1", "r2", "r3", "r4", "r5"],
                "description": "ok",
                "action_steps": ["cluster-level step"],
            },
            "small_needs_more_steps": {
                "auto": False,
                "issue_ids": ["review::s1", "review::s2", "review::s3"],
                "description": "ok",
                "action_steps": ["step one", "step two"],
            },
        }
    }

    gaps = dict(stage_helpers_mod.unenriched_clusters(plan))

    assert "auto_cluster" not in gaps
    assert "empty_cluster" not in gaps
    assert gaps["needs_everything"] == ["description", "action_steps"]
    assert gaps["small_needs_more_steps"] == [
        "action_steps (have 2, need >= 3 or issue_refs covering all 3 issues)"
    ]
    assert "large_has_steps" not in gaps


def test_unenriched_clusters_allows_one_step_for_related_small_issues() -> None:
    plan = {
        "clusters": {
            "two_related": {
                "auto": False,
                "issue_ids": ["review::a", "review::b"],
                "description": "one shared change",
                "action_steps": [
                    {"title": "Apply the shared change", "issue_refs": ["review::a", "review::b"]}
                ],
            },
            "four_related": {
                "auto": False,
                "issue_ids": ["review::c", "review::d", "review::e", "review::f"],
                "description": "one shared change",
                "action_steps": [
                    {
                        "title": "Apply the shared change",
                        "issue_refs": ["review::c", "review::d", "review::e", "review::f"],
                    }
                ],
            },
        }
    }

    assert stage_helpers_mod.unenriched_clusters(plan) == []


def test_unclustered_review_issues_uses_state_when_provided() -> None:
    plan = {
        "clusters": {
            "manual": {"auto": False, "issue_ids": ["review::clustered"]},
            "auto": {"auto": True, "issue_ids": ["review::auto"]},
        },
        "skipped": {
            "review::skipped": {"kind": "permanent"},
            "concerns::skipped": {"kind": "false_positive"},
        },
    }
    state = {
        "issues": {
            "review::clustered": {"status": "open", "detector": "review"},
            "review::leftover": {"status": "open", "detector": "review"},
            "concerns::leftover": {"status": "open", "detector": "concerns"},
            "review::skipped": {"status": "open", "detector": "review"},
            "concerns::skipped": {"status": "open", "detector": "concerns"},
            "subjective_review::placeholder": {
                "status": "open",
                "detector": "subjective_review",
            },
            "review::closed": {"status": "closed", "detector": "review"},
        }
    }

    assert stage_helpers_mod.unclustered_review_issues(plan, state) == [
        "review::leftover",
        "concerns::leftover",
    ]


def test_unclustered_review_issues_falls_back_to_queue_scan() -> None:
    plan = {
        "queue_order": [
            "triage::observe",
            "workflow::score-checkpoint",
            "review::clustered",
            "review::leftover",
            "review::skipped",
            "concerns::leftover",
            "concerns::skipped",
            "structural::ignored",
        ],
        "clusters": {
            "manual": {"auto": False, "issue_ids": ["review::clustered"]}
        },
        "skipped": {
            "review::skipped": {"kind": "permanent"},
            "concerns::skipped": {"kind": "false_positive"},
        },
    }

    assert stage_helpers_mod.unclustered_review_issues(plan) == [
        "review::leftover",
        "concerns::leftover",
    ]


def test_unclustered_review_issues_ignores_stale_frozen_triage_ids() -> None:
    plan = {
        "clusters": {},
        "skipped": {},
        "epic_triage_meta": {
            "active_triage_issue_ids": ["review::open", "review::gone"],
        },
    }
    state = {
        "issues": {
            "review::open": {"status": "open", "detector": "review"},
            "review::closed": {"status": "closed", "detector": "review"},
        }
    }

    assert stage_helpers_mod.unclustered_review_issues(plan, state) == ["review::open"]


def test_empty_frozen_triage_scope_excludes_legacy_manual_clusters() -> None:
    plan = {
        "epic_triage_meta": {"active_triage_issue_ids": []},
        "clusters": {
            "legacy": {"auto": False, "issue_ids": ["review::legacy"]},
        },
    }
    state = {
        "issues": {
            "review::legacy": {"status": "open", "detector": "review"},
        },
    }

    assert stage_helpers_mod.active_triage_issue_scope(plan, state) == set()
    assert stage_helpers_mod.scoped_manual_clusters_with_issues(plan, state) == []


def test_inject_triage_stages_keeps_workflow_prefix_ahead_of_triage() -> None:
    plan = {
        "queue_order": [
            "workflow::communicate-score",
            "workflow::create-plan",
            "review::leftover",
        ]
    }

    inject_triage_stages(plan)

    assert plan["queue_order"][:2] == [
        "workflow::communicate-score",
        "workflow::create-plan",
    ]
    assert plan["queue_order"][2: 2 + len(TRIAGE_STAGE_IDS)] == list(TRIAGE_STAGE_IDS)


def test_validate_stage_report_length_accepts_short_report_for_small_issue_count(capsys) -> None:
    ok = flow_stage_helpers_mod.validate_stage_report_length(
        report="x" * 50,
        issue_count=3,
        guidance="Add more detail.",
    )

    assert ok is True
    assert capsys.readouterr().out == ""


def test_validate_stage_report_length_requires_longer_report_for_larger_issue_count(
    capsys,
) -> None:
    ok = flow_stage_helpers_mod.validate_stage_report_length(
        report="x" * 80,
        issue_count=4,
        guidance="Add concrete evidence.",
    )

    assert ok is False
    out = capsys.readouterr().out
    assert "minimum 100" in out
    assert "Add concrete evidence." in out
