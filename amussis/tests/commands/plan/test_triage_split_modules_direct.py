"""Direct coverage tests for split triage validation modules."""

from __future__ import annotations

import argparse
import copy
import os
import shlex
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.confirmations.basic as confirmations_basic_mod
import amussis.app.commands.plan.triage.confirmations.enrich as confirmations_enrich_mod
import amussis.app.commands.plan.triage.confirmations.organize as confirmations_organize_mod
import amussis.app.commands.plan.triage.display.layout as display_layout_mod
import amussis.app.commands.plan.triage.lifecycle as triage_lifecycle_mod
import amussis.app.commands.plan.triage.stages.commands as stage_commands_mod
import amussis.engine._plan.triage.stages.helpers as stage_helpers_mod
import amussis.app.commands.plan.triage.stages.organize as organize_stage_mod
import amussis.app.commands.plan.triage.validation.completion_policy as completion_policy_mod
import amussis.app.commands.plan.triage.validation.completion_stages as completion_stages_mod
import amussis.engine._plan.triage.validation.completion_decisions as completion_decisions_mod
import amussis.engine._plan.triage.validation.enrich_checks as enrich_checks_mod
import amussis.app.commands.plan.triage.validation.enrich_rendering as enrich_rendering_mod
import amussis.app.commands.plan.triage.validation.organize_rendering as organize_rendering_mod
import amussis.engine._plan.triage.validation.organize_policy as organize_policy_mod
from amussis.app.commands.plan.triage.diagnostics import Diagnostic
from amussis.base.exception_sets import (
    CommandError,
    PlanGateBlockedError,
    TriageValidationError,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine.plan_triage import build_triage_snapshot


def test_active_triage_scope_stays_empty_when_protected_items_exhaust_it() -> None:
    plan = {"epic_triage_meta": {"active_triage_issue_ids": []}}

    assert stage_helpers_mod.active_triage_issue_scope(plan, {"last_scan": "now"}) == set()


def test_active_triage_scope_does_not_absorb_new_reviews_after_empty_freeze() -> None:
    plan = {"epic_triage_meta": {"active_triage_issue_ids": []}}
    state = {
        "last_scan": "now",
        "work_items": {"review::new.py::late": {"detector": "review", "status": "open"}},
    }

    assert stage_helpers_mod.active_triage_issue_scope(plan, state) == set()
    assert stage_helpers_mod.unclustered_review_issues(plan, state) == []


def test_enrich_quality_empty_triage_scope_ignores_historical_clusters(tmp_path: Path) -> None:
    import amussis.engine._plan.triage.validation.enrich_quality as enrich_quality_mod

    plan = {
        "clusters": {
            "historical": {
                "auto": False,
                "issue_ids": ["review::old.py::historic"],
                "action_steps": [{"title": "Historic step"}],
            }
        }
    }
    kwargs = {
        "phase_label": "enrich",
        "bad_paths_severity": "warning",
        "missing_effort_severity": "warning",
        "include_missing_issue_refs": False,
        "include_vague_detail": False,
        "stale_issue_refs_severity": None,
    }

    scoped = enrich_quality_mod.evaluate_enrich_quality(
        plan,
        tmp_path,
        triage_issue_ids=set(),
        **kwargs,
    )
    unscoped = enrich_quality_mod.evaluate_enrich_quality(
        plan,
        tmp_path,
        triage_issue_ids=None,
        **kwargs,
    )

    assert scoped.failures == []
    assert unscoped.failure("underspecified").total == 1


def test_completion_policy_helpers_cover_success_and_fail_paths(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        completion_decisions_mod,
        "scoped_manual_clusters_with_issues",
        lambda _plan, _state=None: ["c1"],
    )
    monkeypatch.setattr(completion_decisions_mod, "active_triage_issue_scope", lambda _plan, _state=None: None)
    monkeypatch.setattr(
        completion_decisions_mod,
        "triage_open_review_ids_from_state",
        lambda _plan, _state: {"review::a.py::id1"},
    )
    monkeypatch.setattr(completion_decisions_mod, "triage_coverage", lambda _plan, open_review_ids: (1, 1, []))
    monkeypatch.setattr(completion_decisions_mod, "unenriched_clusters", lambda _plan, _state=None: [])
    monkeypatch.setattr(completion_decisions_mod, "unclustered_review_issues", lambda _plan, _state: [])
    assert completion_policy_mod._completion_clusters_valid({"clusters": {}}, state={}) is True
    readiness = completion_policy_mod.evaluate_completion_readiness(
        {"clusters": {}},
        state={},
    )
    assert readiness.ok is True
    assert readiness.organized == 1
    assert readiness.total == 1

    assert completion_policy_mod._resolve_completion_strategy("keep", meta={}) == "keep"
    assert completion_policy_mod._resolve_completion_strategy(None, meta={}) is None
    assert completion_policy_mod._completion_strategy_valid("same") is True
    assert completion_policy_mod._completion_strategy_valid("x" * 220) is True
    assert completion_policy_mod._completion_strategy_valid("too short") is False

    assert completion_policy_mod._require_prior_strategy_for_confirm({"strategy_summary": "ok"}) is True
    assert completion_policy_mod._require_prior_strategy_for_confirm({}) is False
    assert completion_policy_mod._confirm_note_valid("x" * 100) is True
    assert completion_policy_mod._confirm_note_valid("short") is False

    assert (
        completion_policy_mod._resolve_confirm_existing_strategy(
            "same",
            has_only_additions=False,
            meta={},
        )
        == "same"
    )
    assert (
        completion_policy_mod._resolve_confirm_existing_strategy(
            None,
            has_only_additions=True,
            meta={},
        )
        == "same"
    )
    assert completion_policy_mod._confirm_strategy_valid("x" * 220) is True
    assert completion_policy_mod._confirm_strategy_valid("short") is False

    monkeypatch.setattr(
        completion_decisions_mod,
        "extract_issue_citations",
        lambda _note, valid_ids: set(valid_ids),
    )
    si = SimpleNamespace(
        new_since_last={"review::a.py::id1"},
        open_issues={"review::a.py::id1": {}},
    )
    assert completion_policy_mod._note_cites_new_issues_or_error("review::a.py::id1", si) is True
    monkeypatch.setattr(completion_decisions_mod, "extract_issue_citations", lambda _note, _ids: set())
    assert completion_policy_mod._note_cites_new_issues_or_error("no citation", si) is False

    out = capsys.readouterr().out
    assert "Strategy too short" in out


@pytest.mark.parametrize(
    "valid_ids",
    [
        {"review::alpha::deadbeef", "review::beta::deadbeef"},
        {
            "review::alpha::deadbeef",
            "review::beta::deadbeef",
            "review::gamma::deadbeef",
        },
    ],
)
def test_completion_note_rejects_ambiguous_bare_hex(valid_ids, capsys) -> None:
    si = SimpleNamespace(
        new_since_last=set(valid_ids),
        review_issues={issue_id: {} for issue_id in valid_ids},
    )

    assert completion_policy_mod._note_cites_new_issues_or_error("deadbeef", si) is False
    assert "Note must cite at least 1 new/changed issue." in capsys.readouterr().out


def test_completion_gate_ignores_only_protected_open_review_ids() -> None:
    plan = empty_plan()
    plan["epic_triage_meta"] = {"protected_review_issue_ids": ["review::held"]}
    state = {
        "issues": {
            "review::held": {"status": "open", "detector": "review"},
        },
    }

    readiness = completion_policy_mod.evaluate_completion_readiness(plan, state)

    assert readiness.ok is True
    assert readiness.open_review_ids == frozenset()


def test_completion_stage_helpers_include_gate_and_auto_confirm_defaults(monkeypatch, capsys) -> None:
    plan = {"clusters": {"a": {"issue_ids": ["id1"], "action_steps": []}}}

    assert (
        completion_stages_mod._require_organize_stage_for_complete(
            plan=plan,
            meta={},
            stages={},
        )
        is False
    )
    assert (
        completion_stages_mod._require_enrich_stage_for_complete(
            plan=plan,
            meta={},
            stages={"organize": {}},
        )
        is False
    )
    assert (
        completion_stages_mod._require_sense_check_stage_for_complete(
            plan=plan,
            meta={},
            stages={"enrich": {}},
        )
        is False
    )

    assert (
        completion_stages_mod._auto_confirm_stage_for_complete(
            plan=plan,
            stages={},
            stage="organize",
            attestation=None,
        )
        is False
    )
    assert (
        completion_stages_mod._auto_confirm_enrich_for_complete(
            plan=plan,
            stages={},
            attestation=None,
        )
        is False
    )
    assert (
        completion_stages_mod._auto_confirm_stage_for_complete(
            plan=plan,
            stages={},
            stage="sense-check",
            attestation=None,
        )
        is False
    )

    out = capsys.readouterr().out
    assert "Cannot complete" in out


def test_enrich_checks_helpers_cover_main_signals(tmp_path) -> None:
    plan = {
        "clusters": {
            "manual": {
                "issue_ids": ["i1", "i2", "i3"],
                "action_steps": [
                    {"title": "Fix A", "detail": "short", "issue_refs": []},
                    {
                        "title": "Fix B",
                        "detail": "edit src/missing/file.ts and update behavior",
                        "issue_refs": ["review::a.py::1"],
                    },
                    {
                        "title": "Fix C",
                        "detail": (
                            "update src/a/file.ts and src/b/file.ts and src/c/file.ts and "
                            "src/d/file.ts and src/e/file.ts and src/f/file.ts"
                        ),
                        "issue_refs": ["review::a.py::2"],
                        "effort": "small",
                    },
                ],
            }
        },
        "issues": {"review::a.py::2": {"status": "wontfix"}},
    }

    assert enrich_checks_mod.underspecified_steps(plan) == [("manual", 1, 3)]
    assert enrich_checks_mod.steps_without_effort(plan) == [("manual", 2, 3)]
    assert enrich_checks_mod.steps_missing_issue_refs(plan) == [("manual", 1, 3)]
    assert enrich_checks_mod.clusters_with_high_step_ratio(plan) == []

    bad_paths = enrich_checks_mod.steps_with_bad_paths(plan, tmp_path)
    assert bad_paths
    vague = enrich_checks_mod.steps_with_vague_detail(plan, tmp_path)
    assert vague
    stale_refs = enrich_checks_mod.steps_referencing_skipped_issues(plan)
    assert stale_refs == [("manual", 3, ["review::a.py::2"])]


@pytest.mark.parametrize(
    "stages",
    [
        {"observe": {}, "reflect": {}},
        {"observe": {}, "reflect": {}, "organize": None},
    ],
)
def test_enrich_rendering_blocks_missing_or_null_organize_stage(stages, capsys) -> None:
    with pytest.raises(PlanGateBlockedError) as excinfo:
        enrich_rendering_mod._require_organize_stage_for_enrich(stages)

    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "Cannot enrich: organize stage not complete." in message
    assert 'amussis plan triage --stage organize --report "..."' in message

    out = capsys.readouterr().out
    assert "Cannot enrich" not in out


def test_enrich_rendering_validates_report_diagnostics(capsys) -> None:
    with pytest.raises(TriageValidationError) as excinfo:
        enrich_rendering_mod._enrich_report_or_error(None)

    assert excinfo.value.exit_code == 2
    message = str(excinfo.value)
    assert "--report is required for --stage enrich." in message
    assert "Summarize the enrichment work you did:" in message
    assert "--report is required" not in capsys.readouterr().out

    with pytest.raises(TriageValidationError) as excinfo:
        enrich_rendering_mod._enrich_report_or_error("x" * 99)

    assert excinfo.value.exit_code == 2
    message = str(excinfo.value)
    assert "Report too short: 99 chars (minimum 100)." in message
    assert "Explain what enrichment you did and why steps are executor-ready." in message
    assert "Report too short" not in capsys.readouterr().out

    report = "x" * 100
    assert enrich_rendering_mod._enrich_report_or_error(report) == report


@pytest.mark.parametrize(
    "dispositions",
    [
        None,
        {},
        {"review::matched": {"decision": "cluster", "target": "actual"}},
    ],
)
def test_organize_rendering_falls_back_when_unified_has_no_mismatches(
    dispositions,
    capsys,
) -> None:
    plan: dict = {"clusters": {"actual": {"issue_ids": ["review::matched"]}}}
    if dispositions is not None:
        plan["epic_triage_meta"] = {"issue_dispositions": dispositions}
    stages: dict = {
        "reflect": {
            "disposition_ledger": [
                {"issue_id": "review::legacy", "decision": "cluster", "target": "expected"}
            ]
        }
    }
    before = copy.deepcopy((plan, stages))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering_mod._validate_organize_against_ledger_or_error(
            plan=plan,
            stages=stages,
        )

    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "1 issue(s) diverge from the reflect plan" in message
    assert "legacy: reflect said cluster" in message
    assert "diverge from the reflect plan" not in capsys.readouterr().out
    assert (plan, stages) == before


def test_organize_rendering_prefers_unified_mismatches(capsys) -> None:
    plan: dict = {
        "epic_triage_meta": {
            "issue_dispositions": {
                "review::unified": {"decision": "cluster", "target": "expected"}
            }
        }
    }
    stages: dict = {
        "reflect": {
            "disposition_ledger": [
                {"issue_id": "review::legacy", "decision": "cluster", "target": "expected"}
            ]
        }
    }

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering_mod._validate_organize_against_ledger_or_error(
            plan=plan,
            stages=stages,
        )

    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "unified: reflect said cluster" in message
    assert "legacy: reflect said cluster" not in message
    assert "reflect said" not in capsys.readouterr().out


def test_organize_rendering_truncates_and_shortens_mismatches(capsys) -> None:
    ledger = [
        {
            "issue_id": f"review::src/example.php::short-{index:02d}",
            "decision": "cluster",
            "target": "expected",
        }
        for index in range(12)
    ]
    plan: dict = {}
    stages: dict = {"reflect": {"disposition_ledger": ledger}}
    before = copy.deepcopy((plan, stages))

    with pytest.raises(PlanGateBlockedError) as excinfo:
        organize_rendering_mod._validate_organize_against_ledger_or_error(
            plan=plan,
            stages=stages,
        )

    assert excinfo.value.exit_code == 3
    message = str(excinfo.value)
    assert "12 issue(s) diverge from the reflect plan" in message
    assert message.count("reflect said") == 10
    for index in range(10):
        assert f"short-{index:02d}: reflect said" in message
    assert "short-10" not in message
    assert "short-11" not in message
    assert "... and 2 more" in message
    assert "review::src/example.php::" not in message
    assert "diverge from the reflect plan" not in capsys.readouterr().out
    assert (plan, stages) == before


def test_confirmation_modules_stage_presence_guards(capsys) -> None:
    args = argparse.Namespace()
    guarded = [
        (confirmations_basic_mod.confirm_observe, "observe"),
        (confirmations_basic_mod.confirm_reflect, "reflect"),
        (confirmations_enrich_mod.confirm_enrich, "enrich"),
        (confirmations_enrich_mod.confirm_sense_check, "sense-check"),
        (confirmations_organize_mod.confirm_organize, "organize"),
    ]
    for confirm_fn, stage in guarded:
        with pytest.raises(PlanGateBlockedError) as excinfo:
            confirm_fn(args, {}, {}, None)

        assert excinfo.value.exit_code == 3
        message = str(excinfo.value)
        assert f"Cannot confirm: {stage} stage not recorded." in message
        assert f'Run: amussis plan triage --stage {stage} --report "..."' in message
        assert "Cannot confirm" not in capsys.readouterr().out


def test_validate_organize_submission_passes_state_to_enrichment_gate(monkeypatch) -> None:
    import amussis.engine._plan.triage.stages.evidence_parsing as evidence_parsing_mod

    captured: dict[str, object] = {}
    state = {"issues": {"review::closed-only": {"status": "closed", "detector": "review"}}}

    monkeypatch.setattr(
        organize_stage_mod,
        "triage_open_review_ids_from_state",
        lambda _plan, _state: set(),
    )
    monkeypatch.setattr(
        organize_stage_mod, "auto_confirm_reflect_for_organize", lambda **_kwargs: True
    )
    monkeypatch.setattr(
        organize_stage_mod,
        "_manual_clusters_or_error",
        lambda _plan, open_review_ids=None: ["manual"],
    )

    def _capture_enriched(plan, actual_state):
        captured["plan"] = plan
        captured["state"] = actual_state
        return True

    monkeypatch.setattr(organize_stage_mod, "_clusters_enriched_or_error", _capture_enriched)
    monkeypatch.setattr(
        organize_stage_mod, "_unclustered_review_issues_or_error", lambda _plan, _state: True
    )
    monkeypatch.setattr(
        organize_stage_mod, "_validate_organize_against_ledger_or_error", lambda **_kwargs: True
    )
    monkeypatch.setattr(
        organize_stage_mod, "validate_backlog_promotions_executed", lambda **_kwargs: []
    )
    monkeypatch.setattr(
        organize_stage_mod, "_enforce_cluster_activity_for_organize", lambda **_kwargs: True
    )
    monkeypatch.setattr(organize_stage_mod, "_organize_report_or_error", lambda report: report)
    monkeypatch.setattr(
        evidence_parsing_mod, "validate_report_references_clusters", lambda _report, _clusters: []
    )

    services = SimpleNamespace(
        collect_triage_input=lambda _plan, _state: {},
        detect_recurring_patterns=lambda *_args, **_kwargs: [],
        save_plan=lambda _plan: None,
    )

    result = organize_stage_mod._validate_organize_submission(
        args=argparse.Namespace(),
        plan={"clusters": {}},
        state=state,
        stages={"observe": {}, "reflect": {}},
        report="x" * 120,
        attestation=None,
        is_reuse=False,
        services=services,
    )

    assert result == (["manual"], "x" * 120)
    assert captured["state"] is state


def test_validate_backlog_promotions_accepts_active_or_queued_members() -> None:
    plan = {
        "queue_order": ["review::ready"],
        "epic_triage_meta": {"protected_review_issue_ids": ["review::held"]},
        "clusters": {
            "auto/active-empty": {
                "issue_ids": [],
                "execution_status": "active",
            },
            "auto/queued-members": {
                "issue_ids": ["review::ready", "review::held"],
                "execution_status": "review",
            },
            "auto/empty-review": {
                "issue_ids": [],
                "execution_status": "review",
            },
        },
    }
    stages = {
        "reflect": {
            "backlog_decisions": [
                {"cluster_name": "auto/active-empty", "decision": "promote"},
                {"cluster_name": "auto/queued-members", "decision": "promote"},
                {"cluster_name": "auto/empty-review", "decision": "promote"},
            ]
        }
    }

    warnings = organize_policy_mod.validate_backlog_promotions_executed(
        plan=plan,
        stages=stages,
    )

    assert warnings == [
        "Reflect requested promoting auto/empty-review but it was not promoted during organize."
    ]


def test_validate_backlog_promotions_preserves_edge_case_order() -> None:
    plan: dict = {
        "queue_order": ["review::held"],
        "epic_triage_meta": {"protected_review_issue_ids": ["review::held"]},
        "clusters": {
            "auto/protected-only": {
                "issue_ids": ["review::held"],
                "execution_status": "review",
            },
            "auto/in-progress": {
                "issue_ids": ["review::running"],
                "execution_status": "in_progress",
            },
            "auto/not-promoted": {
                "issue_ids": ["review::waiting"],
                "execution_status": "review",
            },
        },
    }
    stages: dict = {
        "reflect": {
            "backlog_decisions": [
                {"cluster_name": "auto/missing", "decision": "promote"},
                {"cluster_name": "auto/protected-only", "decision": "promote"},
                {"cluster_name": "auto/in-progress", "decision": "promote"},
                {"cluster_name": "auto/not-promoted", "decision": "skip"},
                {"cluster_name": "auto/not-promoted", "decision": "promote"},
            ]
        }
    }
    before = copy.deepcopy((plan, stages))

    warnings = organize_policy_mod.validate_backlog_promotions_executed(
        plan=plan,
        stages=stages,
    )

    assert warnings == [
        "Reflect requested promoting auto/protected-only but it was not promoted during organize.",
        "Reflect requested promoting auto/in-progress but it was not promoted during organize.",
        "Reflect requested promoting auto/not-promoted but it was not promoted during organize.",
    ]
    assert (plan, stages) == before


def test_confirm_organize_passes_state_to_enrichment_gate(monkeypatch, capsys) -> None:
    captured: dict[str, object] = {}
    state = {"issues": {"review::closed-only": {"status": "closed", "detector": "review"}}}

    monkeypatch.setattr(
        confirmations_organize_mod,
        "ensure_stage_is_confirmable",
        lambda _stages, stage: True,
    )
    monkeypatch.setattr(confirmations_organize_mod, "show_plan_summary", lambda _plan, _state: None)
    monkeypatch.setattr(
        confirmations_organize_mod, "_print_reflect_activity_summary", lambda _plan, _stages: None
    )
    monkeypatch.setattr(confirmations_organize_mod, "count_log_activity_since", lambda _plan, _ts: {})

    def _capture_enriched(plan, actual_state):
        captured["plan"] = plan
        captured["state"] = actual_state
        return True

    monkeypatch.setattr(confirmations_organize_mod, "_require_enriched_clusters", _capture_enriched)
    monkeypatch.setattr(
        confirmations_organize_mod,
        "_require_clustered_review_issues",
        lambda _plan, _state: True,
    )

    services = SimpleNamespace(
        command_runtime=lambda _args: SimpleNamespace(state=state),
    )

    with pytest.raises(TriageValidationError) as excinfo:
        confirmations_organize_mod.confirm_organize(
            argparse.Namespace(),
            {"clusters": {}},
            {"reflect": {"timestamp": ""}},
            None,
            services=services,
        )

    assert captured["state"] is state
    assert excinfo.value.exit_code == 2
    assert (
        'amussis plan triage --confirm organize --attestation "This plan is correct..."'
        in str(excinfo.value)
    )
    assert "--confirm organize" not in capsys.readouterr().out


def test_confirmation_pipeline_structures_enrich_level_results(monkeypatch) -> None:
    import amussis.engine._plan.triage.validation.enrich_quality as enrich_quality_mod

    monkeypatch.setattr(
        enrich_quality_mod,
        "underspecified_steps",
        lambda _plan: [("cluster-a", 2, 4)],
    )
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_with_bad_paths",
        lambda _plan, _root: [("cluster-a", 1, ["src/missing.py"])],
    )
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_without_effort",
        lambda _plan: [("cluster-a", 1, 4)],
    )
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_missing_issue_refs",
        lambda _plan: [("cluster-a", 3, 4)],
    )
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_with_vague_detail",
        lambda _plan, _root: [("cluster-a", 2, "Fix")],
    )
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_referencing_skipped_issues",
        lambda _plan: [("cluster-a", 2, ["review::a.py::id1"])],
    )
    monkeypatch.setattr("amussis.base.discovery.paths.get_project_root", lambda: Path("."))

    report = confirmations_enrich_mod._collect_enrich_level_confirmation_checks(
        {"clusters": {}},
        include_stale_issue_ref_warning=True,
    )

    assert [issue.code for issue in report.failures] == [
        "underspecified",
        "bad_paths",
        "missing_effort",
        "missing_issue_refs",
        "vague_detail",
    ]
    assert report.failure("underspecified") is not None
    assert report.failure("bad_paths") is not None
    assert report.warning("stale_issue_refs") is not None


def test_confirmation_pipeline_can_skip_stale_issue_ref_warnings(monkeypatch) -> None:
    import amussis.engine._plan.triage.validation.enrich_quality as enrich_quality_mod

    monkeypatch.setattr(enrich_quality_mod, "underspecified_steps", lambda _plan: [])
    monkeypatch.setattr(enrich_quality_mod, "steps_with_bad_paths", lambda _plan, _root: [])
    monkeypatch.setattr(enrich_quality_mod, "steps_without_effort", lambda _plan: [])
    monkeypatch.setattr(enrich_quality_mod, "steps_missing_issue_refs", lambda _plan: [])
    monkeypatch.setattr(enrich_quality_mod, "steps_with_vague_detail", lambda _plan, _root: [])
    monkeypatch.setattr(
        enrich_quality_mod,
        "steps_referencing_skipped_issues",
        lambda _plan: [("cluster-a", 1, ["review::a.py::id1"])],
    )
    monkeypatch.setattr("amussis.base.discovery.paths.get_project_root", lambda: Path("."))

    report = confirmations_enrich_mod._collect_enrich_level_confirmation_checks(
        {"clusters": {}},
        include_stale_issue_ref_warning=False,
    )

    assert report.failures == []
    assert report.warnings == []


def test_confirmation_pipeline_threads_triage_issue_scope(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _fake_evaluate(plan, repo_root, **kwargs):
        del plan, repo_root
        captured.update(kwargs)
        return confirmations_enrich_mod._ConfirmationCheckReport(failures=[], warnings=[])

    monkeypatch.setattr(confirmations_enrich_mod, "evaluate_enrich_quality", _fake_evaluate)
    monkeypatch.setattr("amussis.base.discovery.paths.get_project_root", lambda: Path("."))

    report = confirmations_enrich_mod._collect_enrich_level_confirmation_checks(
        {"clusters": {}},
        include_stale_issue_ref_warning=True,
        triage_issue_ids={"review::current::issue"},
    )

    assert report.failures == []
    assert captured["triage_issue_ids"] == {"review::current::issue"}


def test_enrich_quality_scope_excludes_empty_and_historical_clusters() -> None:
    """Current-cycle enrich checks must not inspect historical empty packets."""
    from amussis.engine._plan.triage.validation import (
        enrich_quality as enrich_quality_mod,
    )

    plan = {
        "clusters": {
            "current": {"issue_ids": ["review::current::issue"]},
            "historical": {"issue_ids": ["review::historical::issue"]},
            "completed-empty": {"issue_ids": [], "action_steps": [{"detail": "stale"}]},
        },
    }

    active = enrich_quality_mod._active_cluster_names(
        plan,
        {"review::current::issue"},
    )
    scoped = enrich_quality_mod._scoped_plan(plan, {"review::current::issue"})

    assert active == {"current"}
    assert set(scoped["clusters"]) == {"current"}


def test_validate_attestation_rules() -> None:
    assert confirmations_basic_mod.validate_attestation("mentions naming", "observe", dimensions=["Naming"]) is None
    err = confirmations_basic_mod.validate_attestation(
        "generic text",
        "reflect",
        dimensions=["Naming"],
        cluster_names=["cluster-a"],
    )
    assert err is not None


def test_display_layout_renderers(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        display_layout_mod,
        "print_stage_progress",
        lambda _stages, _plan: print("stage-progress"),
    )

    si = SimpleNamespace(
        open_issues={
            "review::src/a.py::id1": {
                "summary": "Issue one",
                "detail": {"dimension": "naming", "suggestion": "rename value"},
            }
        },
        existing_clusters=[],
        new_since_last={"review::src/a.py::id1"},
        resolved_since_last=set(),
    )
    stages = {"observe": {"report": "observe report"}, "reflect": {"report": "reflect report"}}
    meta = {"strategy_summary": "Legacy strategy summary"}
    plan = {
        "clusters": {
            "manual": {
                "issue_ids": ["review::src/a.py::id1"],
                "action_steps": [{"title": "Do thing"}],
                "description": "manual cluster",
            }
        },
        "queue_order": ["review::src/a.py::id1"],
    }
    state = {"issues": si.open_issues}
    snapshot = build_triage_snapshot(plan, state)

    display_layout_mod.print_dashboard_header(si, stages, meta, plan, snapshot=snapshot)
    display_layout_mod.print_action_guidance(stages, meta, si, plan, snapshot=snapshot)
    display_layout_mod.print_prior_stage_reports(stages)
    display_layout_mod.print_issues_by_dimension(si.open_issues)
    display_layout_mod.show_plan_summary(plan, state)

    out = capsys.readouterr().out
    assert "Cluster triage" in out
    assert "stage-progress" in out
    assert "Review issues by dimension" in out
    assert "Coverage:" in out
    assert "reusing the current enriched cluster plan" in out
