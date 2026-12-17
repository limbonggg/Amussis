"""Direct tests for review importing support modules."""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

import amussis.app.commands.review.importing.cmd as import_cmd_mod
import amussis.app.commands.review.importing.flags as flags_mod
import amussis.app.commands.review.importing.output as import_output_mod
import amussis.app.commands.review.importing.plan_sync as plan_sync_mod
import amussis.app.commands.review.importing.results as results_mod
import amussis.engine._plan.schema.constants as plan_constants_mod
import amussis.intelligence.review.importing.holistic as holistic_import_mod
from amussis.base.config import ConfigView
from amussis.engine._state.progression import (
    append_progression_event,
    load_progression,
)
from amussis.state import empty_state as build_empty_state
from amussis.tests._import_edges import imports_under

@pytest.fixture(autouse=True)
def _stub_plan_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the stubbed plan-sync tests off the developer's real state directory.

    ``sync_plan_after_import`` now holds ``plan_lock`` across its read-modify-
    write. These tests replace the plan document with a plain dict and usually
    leave ``plan_path`` at its default, so a real lock would open the lock file
    of whatever project the suite happens to run in. The locking itself is
    asserted in ``tests/plan/test_import_plan_sync_lock.py``.
    """
    monkeypatch.setattr(
        plan_sync_mod,
        "plan_lock",
        lambda *_args, **_kwargs: contextlib.nullcontext(),
    )


def _empty_visibility_policy() -> SimpleNamespace:
    return SimpleNamespace(
        has_objective_backlog=False,
        unscored_ids=frozenset(),
        stale_ids=frozenset(),
        under_target_ids=frozenset(),
    )


def _score_snapshot(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(**kwargs)


def _no_changes(**kwargs) -> SimpleNamespace:
    return SimpleNamespace(changes=False, **kwargs)


def _patch_basic_plan_sync_runtime(
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan: dict,
) -> None:
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "queue_boundary_ready",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda _plan, _state, target_strict, **_kwargs: plan_sync_mod.ReconcileResult(),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(plan_sync_mod, "append_log_entry", lambda *_a, **_k: None)


def _sync_request(**kwargs) -> object:
    return plan_sync_mod.PlanImportSyncRequest(**kwargs)


def test_plan_sync_uses_narrow_plan_facades() -> None:
    params = plan_sync_mod.PlanImportSyncRequest.__dataclass_params__
    assert params.frozen is True
    assert list(plan_sync_mod.PlanImportSyncRequest.__dataclass_fields__) == [
        "state_file",
        "config",
        "import_file",
        "import_payload",
    ]

    # The facade boundary: ``_plan`` internals are reachable only
    # through the narrow public facades, so plan_sync must not import any
    # ``_plan`` module directly; its plan-state reads come from plan_state.
    assert not imports_under(plan_sync_mod, "amussis.engine._plan")
    assert "amussis.engine.plan_state" in imports_under(
        plan_sync_mod, "amussis.engine"
    )


def test_flags_validation_and_assessment_state_helpers() -> None:
    typed = flags_mod.build_import_load_config(
        lang_name="python",
        import_config=flags_mod.ReviewImportConfig(
            attested_external=True, allow_partial=True
        ),
        override_enabled=False,
        override_attest=None,
    )
    assert typed.attested_external is True
    assert typed.allow_partial is True

    keys = flags_mod.imported_assessment_keys(
        {"assessments": {"Naming Quality": 70, "": 50}}
    )
    assert keys == {"naming_quality"}

    state = {
        "scan_count": 4,
        "subjective_assessments": {"naming_quality": {"source": "holistic"}},
    }
    marked = flags_mod.mark_manual_override_assessments_provisional(
        state,
        assessment_keys={"naming_quality"},
    )
    assert marked == 1
    assert state["subjective_assessments"]["naming_quality"]["provisional_until_scan"] == 6  # scan_count + 2

    cleared = flags_mod.clear_provisional_override_flags(
        state,
        assessment_keys={"naming_quality"},
    )
    assert cleared == 1
    assert state["subjective_assessments"]["naming_quality"]["source"] == "holistic"


def test_sync_plan_after_import_no_living_plan(monkeypatch) -> None:
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: False)
    outcome = plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )
    assert outcome.status == "skipped"


def test_protected_review_issue_ids_for_import_reads_living_plan(monkeypatch, tmp_path) -> None:
    plan_path = tmp_path / "plan.json"
    monkeypatch.setattr(import_cmd_mod, "plan_path_for_state", lambda _path: plan_path)
    monkeypatch.setattr(import_cmd_mod, "has_living_plan", lambda _path, **_kw: True)
    monkeypatch.setattr(
        import_cmd_mod,
        "load_plan",
        lambda _path, **_kw: {
            "epic_triage_meta": {"protected_review_issue_ids": ["review::held"]}
        },
    )

    assert import_cmd_mod._protected_review_issue_ids_for_import(
        tmp_path / "state.json"
    ) == {"review::held"}


def test_sync_plan_after_import_marks_subjective_review_complete_for_current_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = {
        "queue_order": [],
        "refresh_state": {"postflight_scan_completed_at_scan_count": 7},
    }
    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)

    state = {
        "scan_count": 7,
        "subjective_assessments": {
            "naming_quality": {"score": 82.0},
        },
    }
    outcome = plan_sync_mod.sync_plan_after_import(
        state=state,
        diff={"new": 0, "reopened": 0, "auto_resolved": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming Quality": 82}},
        ),
    )

    assert outcome.status == "synced"
    assert plan["refresh_state"]["subjective_review_completed_at_scan_count"] == 7


def test_print_review_import_sync_reports_new_ids_and_triage_commands(capsys) -> None:
    state = {
        "issues": {
            "review::alpha": {"summary": "Alpha summary"},
            "review::beta": {"summary": "Beta summary"},
        }
    }
    result = SimpleNamespace(
        new_ids={"review::alpha", "review::beta"},
        stale_pruned_from_queue=["review::stale"],
        triage_injected=True,
    )

    plan_sync_mod._print_review_import_sync(
        state,
        result,
        workflow_injected=False,
        triage_injected=True,
        outcome=plan_sync_mod.PlanImportSyncOutcome(status="synced"),
    )

    out = capsys.readouterr().out
    assert "2 new review work item(s) added to queue" in out
    assert "Alpha summary" in out
    assert "stale review work item(s) removed from queue" in out
    assert "Stage prompt: amussis plan triage --stage-prompt strategize" in out
    assert "Manual dashboard: amussis plan triage" in out

@pytest.mark.parametrize(
    ("workflow_injected", "triage_injected"),
    [(False, False), (True, False), (False, True), (True, True)],
)
def test_print_review_import_sync_always_prints_triage_guidance_after_next(
    capsys, workflow_injected, triage_injected
) -> None:
    """Triage lines follow ``amussis next`` for every injection-flag combo.

    Regression pin for the footer suppression: the lines used to require
    ``triage_injected and not workflow_injected``, so the documented
    normal path (workflow items injected first) -- and the first-cycle
    path (nothing injected) -- both suppressed triage at import time.
    """
    result = SimpleNamespace(
        new_ids={"review::alpha"},
        stale_pruned_from_queue=[],
    )

    plan_sync_mod._print_review_import_sync(
        {"issues": {"review::alpha": {"summary": "Alpha summary"}}},
        result,
        workflow_injected=workflow_injected,
        triage_injected=triage_injected,
        outcome=plan_sync_mod.PlanImportSyncOutcome(status="synced"),
    )

    out = capsys.readouterr().out
    assert "Stage prompt: amussis plan triage --stage-prompt strategize" in out
    assert "Manual dashboard: amussis plan triage" in out
    assert out.index("Run:    amussis next") < out.index("Stage prompt:")


def test_print_open_review_summary_avoids_duplicate_count_phrase(capsys) -> None:
    next_command = import_output_mod.print_open_review_summary(
        {
            "issues": {
                "review::alpha": {"status": "open", "detector": "review"},
                "review::beta": {"status": "open", "detector": "review"},
            }
        },
        colorize_fn=lambda text, _tone: text,
    )

    out = capsys.readouterr().out
    assert "2 review work items open total" in out
    assert "(2 review work items open total)" not in out
    assert next_command == "amussis show review --status open"


def test_sync_plan_after_import_scopes_living_plan_to_state_file(monkeypatch, tmp_path) -> None:
    seen: dict[str, object] = {}

    def fake_plan_path_for_state(state_path):
        seen["state_path"] = state_path
        return tmp_path / "plan.json"

    def fake_has_living_plan(path=None):
        seen["has_living_plan_path"] = path
        return False

    monkeypatch.setattr(plan_sync_mod, "plan_path_for_state", fake_plan_path_for_state)
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", fake_has_living_plan)

    state_file = tmp_path / "state.json"
    plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
        request=_sync_request(state_file=state_file),
    )

    assert seen["state_path"] == state_file
    assert seen["has_living_plan_path"] == tmp_path / "plan.json"


def test_sync_plan_after_import_emits_plan_checkpoint_when_subjective_review_clears(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    progression_file = tmp_path / "progression.jsonl"
    plan = {
        "queue_order": ["subjective::naming_quality"],
        "plan_start_scores": {
            "strict": 70.0,
            "overall": 72.0,
            "objective": 80.0,
            "verified": 68.0,
        },
        "execution_log": [
            {
                "timestamp": "2026-01-02T00:00:00Z",
                "action": "resolve",
                "issue_ids": ["issue-before"],
            },
            {
                "timestamp": "2026-01-04T00:00:00Z",
                "action": "resolve",
                "issue_ids": ["issue-after"],
            },
            {
                "timestamp": "2026-01-05T00:00:00Z",
                "action": "done",
                "issue_ids": ["issue-done"],
            },
            {
                "timestamp": "2026-01-06T00:00:00Z",
                "action": "skip",
                "issue_ids": ["issue-skip"],
            },
        ],
        "refresh_state": {},
    }
    saved: list[dict] = []
    append_progression_event(
        {
            "event_type": "plan_checkpoint",
            "timestamp": "2026-01-03T00:00:00Z",
            "schema_version": 1,
            "payload": {},
        },
        path=progression_file,
    )

    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(
        "amussis.engine._state.progression_io.progression_path",
        lambda: progression_file,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "save_plan",
        lambda current_plan, _path=None: saved.append(dict(current_plan)),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "queue_boundary_ready",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(plan_sync_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: None,
    )

    def fake_reconcile(_plan, _state, target_strict, **_kwargs):
        _plan["queue_order"] = []
        _plan["previous_plan_start_scores"] = {
            "strict": 70.0,
            "overall": 72.0,
            "objective": 80.0,
            "verified": 68.0,
        }
        _plan["plan_start_scores"] = {
            "strict": 74.5,
            "overall": 76.0,
            "objective": 90.0,
            "verified": 73.5,
        }
        return plan_sync_mod.ReconcileResult(
            communicate_score=plan_constants_mod.QueueSyncResult(
                auto_resolved=["workflow::communicate-score"]
            )
        )

    monkeypatch.setattr(plan_sync_mod, "reconcile_plan", fake_reconcile)

    plan_sync_mod.sync_plan_after_import(
        state={
            "scan_count": 7,
            "issues": {},
            "strict_score": 74.5,
            "overall_score": 76.0,
            "objective_score": 90.0,
            "verified_strict_score": 73.5,
            "dimension_scores": {
                "Naming quality": {"score": 82.0, "strict": 82.0}
            },
        },
        diff={"new": 0, "reopened": 0, "auto_resolved": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming Quality": 82}, "issues": []},
        ),
    )

    events = load_progression(progression_file)
    checkpoint = [e for e in events if e["event_type"] == "plan_checkpoint"][-1]
    payload = checkpoint["payload"]
    assert saved
    assert payload["trigger"] == "subjective_review_cleared"
    assert checkpoint["source_command"] == "review"
    assert "source_command" not in payload
    assert payload["plan_start_scores"]["strict"] == 74.5
    assert payload["previous_plan_start_scores"]["strict"] == 70.0
    assert payload["queue_summary"] == {}
    assert payload["resolved_since_last"] == ["issue-after", "issue-done"]
    assert payload["skipped_since_last"] == ["issue-skip"]
    assert payload["execution_summary"] == {
        "resolve": 1,
        "done": 1,
        "skip": 1,
    }


def test_sync_plan_after_import_does_not_emit_plan_checkpoint_when_boundary_not_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    progression_file = tmp_path / "progression.jsonl"
    plan = {"queue_order": ["subjective::naming_quality"], "refresh_state": {}}

    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    monkeypatch.setattr(
        "amussis.engine._state.progression_io.progression_path",
        lambda: progression_file,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "queue_boundary_ready",
        lambda *_a, **_k: False,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(plan_sync_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda *_a, **_k: pytest.fail("reconcile_plan should not run"),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"scan_count": 7, "issues": {}, "dimension_scores": {}},
        diff={"new": 0, "reopened": 0, "auto_resolved": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming Quality": 82}, "issues": []},
        ),
    )

    events = load_progression(progression_file)
    assert not any(e["event_type"] == "plan_checkpoint" for e in events)


def test_sync_plan_after_import_does_not_emit_plan_checkpoint_when_already_resolved(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    progression_file = tmp_path / "progression.jsonl"
    plan = {
        "queue_order": ["subjective::naming_quality"],
        "previous_plan_start_scores": {"strict": 70.0},
        "refresh_state": {},
    }

    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    monkeypatch.setattr(
        "amussis.engine._state.progression_io.progression_path",
        lambda: progression_file,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "queue_boundary_ready",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(plan_sync_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda *_a, **_k: plan_sync_mod.ReconcileResult(
            communicate_score=plan_constants_mod.QueueSyncResult()
        ),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"scan_count": 7, "issues": {}, "dimension_scores": {}},
        diff={"new": 0, "reopened": 0, "auto_resolved": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming Quality": 82}, "issues": []},
        ),
    )

    events = load_progression(progression_file)
    assert not any(e["event_type"] == "plan_checkpoint" for e in events)


def test_sync_plan_after_import_handles_plan_exceptions(monkeypatch, capsys) -> None:
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(
        plan_sync_mod,
        "load_plan",
        lambda _path=None: (_ for _ in ()).throw(OSError("boom")),
    )
    monkeypatch.setattr(plan_sync_mod, "PLAN_LOAD_EXCEPTIONS", (OSError,))

    outcome = plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )
    err = capsys.readouterr().err
    assert "Plan sync degraded" in err
    assert outcome.status == "degraded"


def test_sync_plan_after_import_runs_review_sync_for_auto_resolved_deltas(monkeypatch) -> None:
    plan: dict = {"queue_order": []}
    seen = {"import_called": False, "reconcile_called": False}

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    def fake_import_sync(_plan, _state, inject_triage=False):
        seen["import_called"] = True
        return None

    monkeypatch.setattr(plan_sync_mod, "sync_plan_after_review_import", fake_import_sync)
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda *_a, **_k: seen.__setitem__("reconcile_called", True) or plan_sync_mod.ReconcileResult(),
    )

    plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 0, "reopened": 0, "auto_resolved": 2},
        assessment_mode="issues_only",
    )

    assert seen["import_called"] is True
    assert seen["reconcile_called"] is True


def test_sync_plan_after_import_prunes_operator_resolved_review_ids_and_logs_delta(
    monkeypatch,
) -> None:
    from amussis.engine.contracts.issues import make_issue
    from amussis.engine.plan_state import empty_plan

    stale = make_issue(
        "review",
        "",
        "holistic::naming_quality::old_naming",
        tier=2,
        confidence="high",
        summary="stale naming finding",
        detail={"holistic": True, "dimension": "naming_quality"},
    )
    stale["status"] = "fixed"
    stale["resolution_attestation"] = {
        "kind": "operator_resolve_missing",
        "text": "checked the omission manually",
        "attested_at": "2026-01-01T00:00:00+00:00",
        "scan_verified": False,
    }
    plan = empty_plan()
    plan["queue_order"] = [stale["id"]]
    state = build_empty_state()
    state["work_items"][stale["id"]] = stale
    state["issues"] = state["work_items"]
    entries: list[tuple[str, dict]] = []
    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    monkeypatch.setattr(
        plan_sync_mod,
        "append_log_entry",
        lambda _plan, action, **kwargs: entries.append((action, kwargs["detail"])),
    )

    outcome = plan_sync_mod.sync_plan_after_import(
        state=state,
        diff={
            "new": 0,
            "auto_resolved": 0,
            "operator_resolved": 1,
            "reopened": 0,
        },
        assessment_mode="issues_only",
    )

    assert outcome.status == "synced"
    assert stale["id"] not in plan["queue_order"]
    assert entries
    action, detail = entries[-1]
    assert action == "review_import_sync"
    assert detail["diff_operator_resolved"] == 1
    assert detail["diff_auto_resolved"] == 0
    assert detail["stale_pruned_from_queue"] == [stale["id"]]


def test_import_holistic_issues_ignores_unknown_context_update_dimensions() -> None:
    state = build_empty_state()

    holistic_import_mod.import_holistic_issues(
        {
            "assessments": {"naming_quality": 90},
            "dimension_judgment": {
                "naming_quality": {
                    "strengths": ["Names are mostly precise."],
                    "dimension_character": "Minor drift remains localized.",
                    "score_rationale": "The naming is mostly dependable with a few rough edges.",
                }
            },
            "issues": [],
            "context_updates": {
                "not_a_real_dimension": {
                    "add": [
                        {
                            "header": "Bogus insight",
                            "description": "Should be ignored.",
                            "settled": False,
                        }
                    ]
                }
            },
        },
        state,
        "python",
    )

    assert state.get("dimension_contexts", {}) == {}


def test_sync_plan_after_import_logs_triage_provenance(monkeypatch) -> None:
    plan: dict = {"queue_order": []}
    entries: list[tuple[str, dict]] = []

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: SimpleNamespace(
            new_ids={"review::x"},
            added_to_queue=["review::x"],
            stale_pruned_from_queue=[],
            triage_injected=False,
            triage_injected_ids=[],
            triage_deferred=False,
        ),
    )
    reconcile_result = plan_sync_mod.ReconcileResult(
        triage=plan_constants_mod.QueueSyncResult(
            injected=["triage::observe", "triage::reflect"],
        )
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda *_a, **_k: reconcile_result,
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "append_log_entry",
        lambda _plan, action, **kwargs: entries.append((action, kwargs["detail"])),
    )

    plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )

    assert entries
    action, detail = entries[-1]
    assert action == "review_import_sync"
    assert detail["triage_injected"] is True
    assert detail["triage_injected_ids"] == ["triage::observe", "triage::reflect"]
    assert detail["triage_deferred"] is False
    assert detail["stale_pruned_from_queue"] == []
    assert detail["sync_status"] == "synced"


def test_sync_plan_after_import_keeps_workflow_before_triage(monkeypatch) -> None:
    plan: dict = {
        "queue_order": [],
        "plan_start_scores": {"strict": 70.0, "overall": 70.0, "objective": 80.0, "verified": 80.0},
    }
    entries: list[tuple[str, dict]] = []

    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    def fake_review_import(_plan, _state, inject_triage=False):
        _plan["queue_order"].append("review::x")
        return SimpleNamespace(
            new_ids={"review::x"},
            added_to_queue=["review::x"],
            stale_pruned_from_queue=[],
            triage_injected=False,
            triage_injected_ids=[],
            triage_deferred=False,
        )

    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: SimpleNamespace(changes=False),
    )
    monkeypatch.setattr(plan_sync_mod, "sync_plan_after_review_import", fake_review_import)
    def fake_reconcile(_plan, _state, target_strict, **_kwargs):
        _plan["queue_order"].extend(
            ["workflow::create-plan", "triage::observe"]
        )
        plan_constants_mod.normalize_queue_workflow_and_triage_prefix(_plan["queue_order"])
        _plan["previous_plan_start_scores"] = {}
        return plan_sync_mod.ReconcileResult(
            communicate_score=plan_constants_mod.QueueSyncResult(
                auto_resolved=["workflow::communicate-score"]
            ),
            create_plan=plan_constants_mod.QueueSyncResult(
                injected=["workflow::create-plan"]
            ),
            triage=plan_constants_mod.QueueSyncResult(injected=["triage::observe"]),
        )
    monkeypatch.setattr(plan_sync_mod, "reconcile_plan", fake_reconcile)
    monkeypatch.setattr(plan_sync_mod, "queue_boundary_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        plan_sync_mod,
        "append_log_entry",
        lambda _plan, action, **kwargs: entries.append((action, kwargs["detail"])),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {"review::x": {"summary": "new review work item"}}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="trusted_internal",
    )

    assert plan["queue_order"][:2] == [
        "workflow::create-plan",
        "triage::observe",
    ]
    assert plan["queue_order"].index("workflow::create-plan") < plan["queue_order"].index("triage::observe")
    assert plan["previous_plan_start_scores"] == {}
    action, detail = entries[-1]
    assert action == "review_import_sync"
    assert detail["workflow_injected_ids"] == ["workflow::create-plan"]


def _import_sync_entry_mocks(monkeypatch, plan, seen):
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: SimpleNamespace(
            new_ids={"review::x"},
            added_to_queue=["review::x"],
            stale_pruned_from_queue=[],
            triage_injected=False,
            triage_injected_ids=[],
            triage_deferred=False,
        ),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda _plan, _state, assessment_mode, **_kwargs: _no_changes(),
    )

    def _reconcile(_plan, _state, target_strict, **_kwargs):
        seen.append("reconcile")
        _plan["queue_order"].append("workflow::create-plan")
        return plan_sync_mod.ReconcileResult()

    monkeypatch.setattr(plan_sync_mod, "reconcile_plan", _reconcile)
    monkeypatch.setattr(plan_sync_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        plan_sync_mod, "maybe_append_entered_planning", lambda *_a, **_k: None
    )


def test_sync_plan_after_import_reconciles_when_queued_id_is_closed(monkeypatch) -> None:
    """A closed queued record must not hold the pre-import boundary gate.

    The queue still lists ``unused::a`` but state already marks it
    fixed, so the import reconciles and the workflow item lands.
    """
    plan = {"queue_order": ["unused::a"]}
    seen: list[str] = []
    _import_sync_entry_mocks(monkeypatch, plan, seen)
    closed_issue = {
        "id": "unused::a",
        "detector": "unused",
        "status": "fixed",
        "file": "src/a.py",
        "tier": 1,
        "confidence": "high",
        "summary": "unused::a",
        "detail": {},
    }

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {"unused::a": closed_issue}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )

    assert seen == ["reconcile"]
    assert "workflow::create-plan" in plan["queue_order"]


def test_sync_plan_after_import_holds_boundary_for_unreadable_sibling(
    monkeypatch, tmp_path
) -> None:
    """An absent queued id beside an unreadable sibling state stays held."""
    (tmp_path / "state-rust.json").write_text("not json", encoding="utf-8")
    plan = {"queue_order": ["unused::foreign"]}
    seen: list[str] = []
    _import_sync_entry_mocks(monkeypatch, plan, seen)

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
        request=_sync_request(state_file=tmp_path / "state.json"),
    )

    assert seen == []


def test_sync_plan_after_import_reuses_plan_aware_policy(monkeypatch) -> None:
    plan: dict = {"queue_order": []}
    seen: dict[str, object] = {}

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)

    def fake_reconcile(_plan, _state, target_strict, **_kwargs):
        seen["target_strict"] = target_strict
        seen["plan"] = _plan
        return plan_sync_mod.ReconcileResult()

    monkeypatch.setattr(plan_sync_mod, "reconcile_plan", fake_reconcile)

    plan_sync_mod.sync_plan_after_import(
        state={},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
        request=_sync_request(config=ConfigView.from_mapping({"target_strict_score": 97})),
    )

    assert seen["target_strict"] == 97.0
    assert seen["plan"] is plan


def test_sync_plan_after_import_preserves_scan_phase_for_temporary_skips(
    monkeypatch,
) -> None:
    plan: dict = {
        "queue_order": [],
        "skipped": {
            "review::deferred": {
                "issue_id": "review::deferred",
                "kind": "temporary",
            }
        },
        "refresh_state": {"postflight_scan_completed_at_scan_count": 3},
    }
    saved: list[dict] = []

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda current_plan, _path=None: saved.append(dict(current_plan)))
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: SimpleNamespace(
            new_ids={"review::new"},
            added_to_queue=["review::new"],
            triage_injected=False,
            stale_pruned_from_queue=[],
            triage_injected_ids=[],
            triage_deferred=False,
        ),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda _plan, _state, target_strict, **_kwargs: _plan["refresh_state"].__setitem__("lifecycle_phase", "plan")
        or plan_sync_mod.ReconcileResult(lifecycle_phase="scan", lifecycle_phase_changed=True),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {"review::new": {"summary": "new review work item"}}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )

    assert plan["refresh_state"]["lifecycle_phase"] == "plan"
    assert saved


def test_sync_plan_after_import_prunes_covered_subjective_ids(monkeypatch) -> None:
    plan: dict = {
        "queue_order": ["subjective::naming_quality", "review::existing"],
        "clusters": {
            "auto/initial-review": {
                "name": "auto/initial-review",
                "description": "Initial review of 3 unscored subjective dimensions",
                "issue_ids": [
                    "subjective::naming_quality",
                    "subjective::design_coherence",
                    "subjective::api_contrast",
                ],
            }
        },
    }

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: SimpleNamespace(
            new_ids={"review::new"},
            added_to_queue=["review::new"],
            triage_injected=False,
            stale_pruned_from_queue=[],
            covered_subjective_pruned_from_queue=[],
            triage_injected_ids=[],
            triage_deferred=False,
        ),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {"review::new": {"summary": "new review work item"}}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming quality": 80}, "issues": []},
        ),
    )

    assert "subjective::naming_quality" not in plan["queue_order"]
    cluster = plan["clusters"]["auto/initial-review"]
    # Retired mirror rows are stripped at load; the covered dimension
    # leaves the cluster and no mirror members remain to describe.
    assert "subjective::naming_quality" not in cluster["issue_ids"]
    assert all(
        not issue_id.startswith("subjective::") for issue_id in cluster["issue_ids"]
    )


def test_prune_covered_subjective_ids_never_rewrites_user_description() -> None:
    """The plan_sync prune refreshes generated-template counts only.

    ``plan cluster --description "Fix 5 hotspots in the parser module"`` is
    user-owned prose. A first cut refreshed the first number in ANY
    description, silently rewriting it to "Fix 1 hotspots…"; only the engine's
    generated templates carry a prune-invalidated count.
    """
    plan: dict = {
        "queue_order": ["subjective::a", "subjective::b"],
        "clusters": {
            "manual/hotspots": {
                "name": "manual/hotspots",
                "description": "Fix 5 hotspots in the parser module",
                "issue_ids": ["subjective::a", "subjective::b"],
            }
        },
    }

    pruned = plan_sync_mod._prune_covered_subjective_ids_from_plan(
        plan, covered_ids=("subjective::a",)
    )

    assert pruned == ["subjective::a"]
    cluster = plan["clusters"]["manual/hotspots"]
    assert cluster["issue_ids"] == ["subjective::b"]
    assert cluster["description"] == "Fix 5 hotspots in the parser module", (
        "a prune must never rewrite a user-authored description"
    )


def test_prune_covered_subjective_ids_refreshes_under_target_description() -> None:
    """The third generated template ("Consider re-reviewing …") refreshes too.

    ``_prune_covered_subjective_ids_from_plan`` filters every cluster; the
    under-target cluster carries the same prune-invalidated count as the
    initial-review and re-review templates.
    """
    plan: dict = {
        "queue_order": ["subjective::a", "subjective::b", "subjective::c"],
        "clusters": {
            "auto/under-target": {
                "name": "auto/under-target",
                "description": "Consider re-reviewing 3 dimensions under target score",
                "issue_ids": ["subjective::a", "subjective::b", "subjective::c"],
            }
        },
    }

    pruned = plan_sync_mod._prune_covered_subjective_ids_from_plan(
        plan, covered_ids=("subjective::a", "subjective::b")
    )

    assert pruned == ["subjective::a", "subjective::b"]
    cluster = plan["clusters"]["auto/under-target"]
    assert cluster["issue_ids"] == ["subjective::c"]
    assert (
        cluster["description"]
        == "Consider re-reviewing 1 dimensions under target score"
    )


def test_sync_plan_after_import_uses_pre_import_boundary_for_reconcile(monkeypatch) -> None:
    plan: dict = {"queue_order": []}
    seen = {"reconcile_called": False}

    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_plan_after_review_import",
        lambda _plan, _state, inject_triage=False: (
            _plan["queue_order"].append("review::new")
            or SimpleNamespace(
                new_ids={"review::new"},
                added_to_queue=["review::new"],
                triage_injected=False,
                stale_pruned_from_queue=[],
                covered_subjective_pruned_from_queue=[],
                triage_injected_ids=[],
                triage_deferred=False,
            )
        ),
    )
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda *_a, **_k: seen.__setitem__("reconcile_called", True)
        or plan_sync_mod.ReconcileResult(),
    )

    plan_sync_mod.sync_plan_after_import(
        state={"issues": {"review::new": {"summary": "new review work item"}}},
        diff={"new": 1, "reopened": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={"assessments": {"Naming quality": 80}, "issues": []},
        ),
    )

    assert seen["reconcile_called"] is True

def test_sync_plan_after_import_imported_ids_do_not_starve_workflow_triage(
    monkeypatch, capsys
) -> None:
    """Import-shaped pin: workflow/triage inject ahead of imported ids.

    The real review-import sync appends the probe review id to an empty
    (boundary-ready) queue, then the real reconcile runs.  Before the fix
    that very append starved the boundary block -- and collapsed the
    plan-aware objective-backlog policy to zero -- so neither
    ``workflow::create-plan`` nor the triage stages injected until the
    review id had already been resolved as execution work.
    """
    from amussis.engine._plan.schema import empty_plan
    from amussis.engine._work_queue.snapshot import build_queue_snapshot

    plan = empty_plan()
    issues = {
        "review::probe-1": {
            "id": "review::probe-1",
            "detector": "review",
            "status": "open",
            "file": "src/a.py",
            "summary": "Probe finding",
            "tier": 1,
            "confidence": "low",
        },
        "unused::obj-1": {
            "id": "unused::obj-1",
            "detector": "unused",
            "status": "open",
            "file": "src/b.py",
            "summary": "Objective finding",
            "tier": 3,
            "confidence": "high",
        },
    }
    state = {
        "issues": issues,
        "work_items": dict(issues),
        "scan_count": 5,
        "scan_path": "src",
        "dimension_scores": {},
        "subjective_assessments": {},
    }
    monkeypatch.setattr(plan_sync_mod, "has_living_plan", lambda _path=None: True)
    monkeypatch.setattr(plan_sync_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(plan_sync_mod, "save_plan", lambda _plan, _path=None: None)
    monkeypatch.setattr(
        plan_sync_mod,
        "sync_import_scores_needed",
        lambda *_args, **_kwargs: _no_changes(),
    )
    monkeypatch.setattr(
        plan_sync_mod, "maybe_append_entered_planning", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        plan_sync_mod, "append_progression_event", lambda *_a, **_k: None
    )
    # Deliberately NOT mocked: queue_boundary_ready,
    # sync_plan_after_review_import, and reconcile_plan all run for real.

    outcome = plan_sync_mod.sync_plan_after_import(
        state=state,
        diff={"new": 1, "reopened": 0},
        assessment_mode="issues_only",
    )

    assert outcome.status == "synced"
    queue = plan["queue_order"]
    assert "review::probe-1" in queue
    assert "workflow::create-plan" in queue
    assert queue.index("workflow::create-plan") < queue.index("review::probe-1")
    assert any(item_id.startswith("triage::") for item_id in queue)
    snapshot = build_queue_snapshot(state, plan=plan)
    assert [item["id"] for item in snapshot.execution_items] == [
        "workflow::create-plan"
    ]
    out = capsys.readouterr().out
    assert "Stage prompt: amussis plan triage --stage-prompt strategize" in out
    assert "Manual dashboard: amussis plan triage" in out


def test_sync_plan_after_import_skips_mid_cycle_reconcile_for_assessment_only_import(
    monkeypatch,
) -> None:
    plan: dict = {
        "queue_order": [
            "subjective::design_coherence",
            "subjective::naming_quality",
        ],
        "clusters": {
            "auto/initial-review": {
                "name": "auto/initial-review",
                "description": "Initial review of 2 unscored subjective dimensions",
                "issue_ids": [
                    "subjective::design_coherence",
                    "subjective::naming_quality",
                ],
                "created_at": "old",
                "updated_at": "old",
                "auto": True,
                "cluster_key": "subjective::unscored",
                "action": (
                    "amussis review --prepare --dimensions "
                    "design_coherence,naming_quality"
                ),
                "user_modified": False,
            }
        },
        "overrides": {
            "subjective::design_coherence": {
                "issue_id": "subjective::design_coherence",
                "cluster": "auto/initial-review",
                "created_at": "old",
                "updated_at": "old",
            },
            "subjective::naming_quality": {
                "issue_id": "subjective::naming_quality",
                "cluster": "auto/initial-review",
                "created_at": "old",
                "updated_at": "old",
            },
        },
    }
    state = {
        "issues": {},
        "scan_count": 2,
        "dimension_scores": {
            "Design coherence": {
                "score": 80.0,
                "strict": 80.0,
                "checks": 1,
                "failing": 0,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "design_coherence",
                        "placeholder": False,
                    }
                },
            },
            "Naming quality": {
                "score": 78.0,
                "strict": 78.0,
                "checks": 1,
                "failing": 0,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": False,
                    }
                },
            },
        },
        "subjective_assessments": {
            "design_coherence": {"score": 80.0, "needs_review_refresh": True},
            "naming_quality": {"score": 78.0, "needs_review_refresh": True},
        },
    }
    _patch_basic_plan_sync_runtime(monkeypatch, plan=plan)
    reconcile_calls: list[tuple[dict, dict, float]] = []
    monkeypatch.setattr(
        plan_sync_mod,
        "reconcile_plan",
        lambda _plan, _state, target_strict, **_kwargs: reconcile_calls.append((_plan, _state, target_strict))
        or plan_sync_mod.ReconcileResult(),
    )
    monkeypatch.setattr(plan_sync_mod, "queue_boundary_ready", lambda *_a, **_k: False)
    monkeypatch.setattr(
        plan_sync_mod,
        "append_log_entry",
        lambda *_a, **_k: None,
    )

    plan_sync_mod.sync_plan_after_import(
        state=state,
        diff={"new": 0, "reopened": 0, "auto_resolved": 0},
        assessment_mode="trusted_internal",
        request=_sync_request(
            import_payload={
                "assessments": {
                    "Design coherence": 80,
                    "Naming quality": 78,
                },
                "issues": [],
            },
        ),
    )

    assert reconcile_calls == []
    assert plan["queue_order"] == []
    assert plan["clusters"]["auto/initial-review"]["issue_ids"] == []


def test_refresh_scorecard_after_import_only_for_trusted_assessments(monkeypatch) -> None:
    calls: list[tuple[object, dict, dict]] = []
    monkeypatch.setattr(
        import_cmd_mod,
        "emit_scorecard_badge",
        lambda args, config, state: (calls.append((args, config, state)), (None, None))[1],
    )

    trusted = SimpleNamespace(assessments_present=True, trusted=True)
    skipped = SimpleNamespace(assessments_present=True, trusted=False)
    scan_state = {
        "last_scan": "2026-03-10T00:00:00+00:00",
        "dimension_scores": {
            "Code quality": {
                "checks": 10,
                "score": 95.0,
                "strict": 95.0,
                "detectors": {"smells": {"potential": 10}},
            },
            "Naming quality": {
                "checks": 10,
                "score": 80.0,
                "strict": 80.0,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"}
                },
            },
        },
    }

    assert import_cmd_mod._refresh_scorecard_after_import(
        state=scan_state,
        config=ConfigView.from_mapping({"badge_path": "scorecard.png"}),
        assessment_policy=trusted,
    ) is True
    assert len(calls) == 1

    assert import_cmd_mod._refresh_scorecard_after_import(
        state=scan_state,
        config=ConfigView.from_mapping({"badge_path": "scorecard.png"}),
        assessment_policy=skipped,
    ) is False
    assert len(calls) == 1

    assert import_cmd_mod._refresh_scorecard_after_import(
        state={"strict_score": 74.5},
        config=ConfigView.from_mapping({"badge_path": "scorecard.png"}),
        assessment_policy=trusted,
    ) is False
    assert len(calls) == 1


def test_refresh_scorecard_after_import_skips_subjective_only_state(monkeypatch) -> None:
    calls: list[tuple[object, dict, dict]] = []
    monkeypatch.setattr(
        import_cmd_mod,
        "emit_scorecard_badge",
        lambda args, config, state: (calls.append((args, config, state)), (None, None))[1],
    )
    trusted = SimpleNamespace(assessments_present=True, trusted=True)
    subjective_only_state = {
        "last_scan": "2026-03-10T00:00:00+00:00",
        "dimension_scores": {
            "Naming quality": {
                "checks": 10,
                "score": 100.0,
                "strict": 100.0,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"}
                },
            }
        },
    }

    assert import_cmd_mod._refresh_scorecard_after_import(
        state=subjective_only_state,
        config=ConfigView.from_mapping({"badge_path": "scorecard.png"}),
        assessment_policy=trusted,
    ) is False
    assert calls == []


def test_report_review_import_outcome_writes_query_payload(monkeypatch) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(results_mod.narrative_core, "compute_narrative", lambda *_a, **_k: {"summary": "ok"})
    monkeypatch.setattr(results_mod, "print_skipped_validation_details", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "print_assessments_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(
        results_mod,
        "print_open_review_summary",
        lambda *_a, **_k: "amussis next",
    )
    monkeypatch.setattr(results_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "write_query", lambda payload: captured.append(payload))

    results_mod.report_review_import_outcome(
        state={"issues": {}},
        lang_name="python",
        config=ConfigView.from_mapping({}),
        diff={"new": 2, "auto_resolved": 1, "reopened": 0},
        prev=SimpleNamespace(overall=0),
        label="Holistic review",
        provisional_count=0,
        assessment_policy=SimpleNamespace(mode="issues_only", trusted=False, reason="untrusted"),
    )

    assert captured
    payload = captured[0]
    assert payload["command"] == "review"
    assert payload["action"] == "import"
    assert payload["next_command"] == "amussis next"
    assert payload["assessment_import"]["mode"] == "issues_only"
    assert payload["assessment_import"]["provenance_label"] == "none"
    assert "subjective_at_target" not in payload


def test_report_review_import_outcome_separates_operator_resolved(
    capsys, monkeypatch
) -> None:
    captured: list[dict] = []
    monkeypatch.setattr(
        results_mod.narrative_core, "compute_narrative", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(
        results_mod, "print_skipped_validation_details", lambda *_a, **_k: None
    )
    monkeypatch.setattr(results_mod, "print_assessments_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(
        results_mod,
        "print_open_review_summary",
        lambda *_a, **_k: "amussis next",
    )
    monkeypatch.setattr(
        results_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        results_mod, "write_query", lambda payload: captured.append(payload)
    )

    results_mod.report_review_import_outcome(
        state={"issues": {}},
        lang_name="python",
        config=ConfigView.from_mapping({}),
        diff={
            "new": 0,
            "auto_resolved": 0,
            "operator_resolved": 1,
            "reopened": 0,
            "resolved_details": [
                {
                    "id": "review::holistic::naming_quality::old",
                    "dimension": "naming_quality",
                    "identifier": "old",
                    "via": "operator_resolve_missing",
                }
            ],
        },
        prev=SimpleNamespace(overall=0),
        label="Holistic review",
        provisional_count=0,
        assessment_policy=SimpleNamespace(
            mode="issues_only", trusted=False, reason="untrusted"
        ),
    )

    out = capsys.readouterr().out
    assert (
        "+0 new issues (review issues), 0 resolved, 1 operator-resolved, 0 reopened"
        in out
    )
    assert "fixed on operator confirmation via --resolve-missing" in out
    assert "unverified, not scan-verified" in out
    assert captured
    assert captured[0]["diff"]["operator_resolved"] == 1
    assert captured[0]["diff"]["auto_resolved"] == 0
    assert captured[0]["diff"]["resolved_details"][0]["via"] == (
        "operator_resolve_missing"
    )


def test_report_review_import_outcome_reports_provisional_warning(capsys, monkeypatch) -> None:
    monkeypatch.setattr(results_mod.narrative_core, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(results_mod, "print_skipped_validation_details", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "print_assessments_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(
        results_mod,
        "print_open_review_summary",
        lambda *_a, **_k: "amussis next",
    )
    monkeypatch.setattr(results_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "write_query", lambda _payload: None)

    results_mod.report_review_import_outcome(
        state={"issues": {}},
        lang_name="python",
        config=ConfigView.from_mapping({}),
        diff={"new": 1, "auto_resolved": 0, "reopened": 0},
        prev=SimpleNamespace(overall=0),
        label="Holistic review",
        provisional_count=2,
        assessment_policy=SimpleNamespace(mode="manual_override", trusted=False, reason="manual"),
    )

    out = capsys.readouterr().out
    assert "manual override assessments are provisional" in out


def test_report_review_import_outcome_renders_diff_warnings(capsys, monkeypatch) -> None:
    """Cross-dimension duplicate warnings must reach the import output.

    ``diff["warnings"]`` carried the annotation lines but nothing printed
    them; this pins the renderer so a warn-only flag is never silent.
    """
    monkeypatch.setattr(results_mod.narrative_core, "compute_narrative", lambda *_a, **_k: {})
    monkeypatch.setattr(results_mod, "print_skipped_validation_details", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "print_assessments_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(
        results_mod,
        "print_open_review_summary",
        lambda *_a, **_k: "amussis next",
    )
    monkeypatch.setattr(results_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
    monkeypatch.setattr(results_mod, "write_query", lambda _payload: None)

    results_mod.report_review_import_outcome(
        state={"issues": {}},
        lang_name="python",
        config=ConfigView.from_mapping({}),
        diff={
            "new": 2,
            "auto_resolved": 0,
            "reopened": 0,
            "warnings": [
                "possible cross-dimension duplicate on src/a.py (warn-only)"
            ],
        },
        prev=SimpleNamespace(overall=0),
        label="Holistic review",
        provisional_count=0,
        assessment_policy=SimpleNamespace(mode="issues_only", trusted=False, reason="untrusted"),
    )

    out = capsys.readouterr().out
    assert "Warning: possible cross-dimension duplicate on src/a.py" in out


