"""Direct tests for resolve living-plan helpers."""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.resolve.living_plan as living_plan_mod
from amussis.engine.plan_ops import skip_items


def _args(*, status: str = "fixed", note: str | None = None) -> argparse.Namespace:
    return argparse.Namespace(status=status, note=note)


def test_capture_cluster_context_returns_remaining_counts() -> None:
    plan = {
        "overrides": {
            "a": {"cluster": "epic/x"},
            "b": {"cluster": "epic/x"},
        },
        "clusters": {"epic/x": {"issue_ids": ["a", "b", "c"]}},
    }
    ctx = living_plan_mod.capture_cluster_context(plan, ["a", "b"])
    assert ctx.cluster_name == "epic/x"
    assert ctx.cluster_completed is False
    assert ctx.cluster_remaining == 1

    done_ctx = living_plan_mod.capture_cluster_context(plan, ["a", "b", "c"])
    assert done_ctx.cluster_completed is True
    assert done_ctx.cluster_remaining == 0


def test_completed_cluster_names_returns_all_empty_clusters() -> None:
    plan = {
        "overrides": {
            "a": {"cluster": "epic/x"},
            "b": {"cluster": "epic/x"},
            "c": {"cluster": "epic/y"},
            "d": {"cluster": "epic/y"},
        },
        "clusters": {
            "epic/x": {"issue_ids": ["a", "b"]},
            "epic/y": {"issue_ids": ["c", "d"]},
        },
    }

    assert living_plan_mod._completed_cluster_names(plan, ["a", "b", "c", "d"]) == [
        "epic/x",
        "epic/y",
    ]


def test_update_living_plan_after_resolve_no_living_plan(monkeypatch) -> None:
    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: False)
    plan, ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(),
        all_resolved=["x"],
        attestation="attest",
    )
    assert plan is None
    assert ctx.cluster_name is None


def test_update_living_plan_after_resolve_fixed_flow(monkeypatch, capsys) -> None:
    plan = {
        "queue_order": ["a"],
        "overrides": {"a": {"cluster": "epic/a"}},
        "clusters": {"epic/a": {"issue_ids": ["a"]}},
    }
    calls: list[str] = []
    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(living_plan_mod, "purge_ids", lambda _plan, _ids: 1)
    monkeypatch.setattr(
        living_plan_mod, "auto_complete_steps", lambda _plan, **_kwargs: ["step complete"]
    )
    monkeypatch.setattr(
        living_plan_mod, "append_log_entry", lambda *_a, **_k: calls.append("log")
    )
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: calls.append("add")
    )
    monkeypatch.setattr(
        living_plan_mod,
        "invalidate_postflight_scan",
        lambda *_a, **_k: calls.append("clear"),
    )
    monkeypatch.setattr(
        living_plan_mod, "save_plan", lambda _plan, _p=None: calls.append("save")
    )

    updated_plan, ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["a"],
        attestation="attest",
    )

    out = capsys.readouterr().out
    assert updated_plan is plan
    assert ctx.cluster_completed is True
    assert "step complete" in out
    assert "Plan updated: 1 item(s)" in out
    assert calls.count("log") == 2
    assert "add" in calls and "clear" in calls and "save" in calls


def test_update_living_plan_auto_completes_steps_after_fixed_resolve(
    monkeypatch,
) -> None:
    resolved_id = "review::core::fixed_elsewhere"
    plan = {
        "queue_order": [resolved_id],
        "execution_log": [],
        "overrides": {resolved_id: {"cluster": "core"}},
        "clusters": {
            "core": {
                "issue_ids": [resolved_id],
                "action_steps": [
                    {
                        "title": "Finish the core migration",
                        "issue_refs": ["fixed_elsewhere"],
                    }
                ],
            }
        },
    }

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: False
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda *_a, **_k: None)

    updated_plan, _ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed"),
        all_resolved=[resolved_id],
        attestation="attest",
    )

    assert updated_plan is plan
    resolve_entries = [
        entry for entry in plan["execution_log"] if entry.get("action") == "resolve"
    ]
    assert resolve_entries and resolve_entries[0]["detail"]["status"] == "fixed"
    assert plan["clusters"]["core"]["action_steps"][0]["done"] is True


def test_update_living_plan_keeps_temporary_skipped_steps_incomplete(
    monkeypatch,
) -> None:
    blocked_id = "review::core::external_release_gate"
    resolved_id = "review::other::fixed_elsewhere"
    plan = {
        "queue_order": [blocked_id, resolved_id],
        "execution_log": [],
        "overrides": {
            blocked_id: {"cluster": "core"},
            resolved_id: {"cluster": "other"},
        },
        "clusters": {
            "core": {
                "issue_ids": [blocked_id],
                "action_steps": [
                    {
                        "title": "Retire the external bridge",
                        "issue_refs": ["external_release_gate"],
                    }
                ],
            },
            "other": {"issue_ids": [resolved_id]},
        },
    }
    skip_items(plan, [blocked_id], kind="temporary")

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: False
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda *_a, **_k: None)

    updated_plan, _ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed"),
        all_resolved=[resolved_id],
        attestation="attest",
    )

    assert updated_plan is plan
    assert plan["skipped"][blocked_id]["kind"] == "temporary"
    assert plan["clusters"]["core"]["action_steps"][0].get("done") is not True


def test_update_living_plan_after_resolve_marks_all_completed_clusters_done(
    monkeypatch,
) -> None:
    plan = {
        "queue_order": ["a", "b"],
        "active_cluster": "epic/y",
        "overrides": {
            "a": {"cluster": "epic/x"},
            "b": {"cluster": "epic/y"},
        },
        "clusters": {
            "epic/x": {"issue_ids": ["a"], "execution_status": "active"},
            "epic/y": {"issue_ids": ["b"], "execution_status": "active"},
        },
    }
    calls: list[tuple[str, str | None]] = []

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(living_plan_mod, "purge_ids", lambda _plan, _ids: 2)
    monkeypatch.setattr(living_plan_mod, "auto_complete_steps", lambda _plan, **_kwargs: [])
    monkeypatch.setattr(
        living_plan_mod,
        "append_log_entry",
        lambda _plan, event, **kwargs: calls.append(
            (event, kwargs.get("cluster_name"))
        ),
    )
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: None
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda _plan, _p=None: None)

    updated_plan, ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["a", "b"],
        attestation="attest",
    )

    assert updated_plan is plan
    assert ctx.cluster_name == "epic/x"
    assert updated_plan["clusters"]["epic/x"]["execution_status"] == "done"
    assert updated_plan["clusters"]["epic/y"]["execution_status"] == "done"
    assert updated_plan["active_cluster"] is None
    assert calls == [
        ("resolve", None),
        ("cluster_done", "epic/x"),
        ("cluster_done", "epic/y"),
    ]


def test_update_living_plan_after_resolve_reconciles_when_queue_drains(
    monkeypatch,
) -> None:
    plan = {
        "queue_order": ["workflow::create-plan"],
        "overrides": {},
        "clusters": {},
    }
    state = {"subjective_integrity": {"target_score": 97.0}}
    seen: list[object] = []

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)

    def _purge(_plan, _ids):
        _plan["queue_order"] = []
        return 1

    monkeypatch.setattr(living_plan_mod, "purge_ids", _purge)
    monkeypatch.setattr(living_plan_mod, "auto_complete_steps", lambda _plan, **_kwargs: [])
    monkeypatch.setattr(living_plan_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: None
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda _plan, _p=None: None)
    monkeypatch.setattr(living_plan_mod, "queue_boundary_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        living_plan_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 97.0,
    )
    monkeypatch.setattr(
        living_plan_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", target_strict, _state)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": False, "lifecycle_phase": "execute"},
        )(),
    )

    living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["workflow::create-plan"],
        attestation="attest",
        state=state,
    )

    assert ("target", state, {}) in seen
    assert ("reconcile", 97.0, state) in seen


def test_update_living_plan_after_resolve_skips_reconcile_without_state(
    monkeypatch,
) -> None:
    plan = {
        "queue_order": ["a"],
        "overrides": {},
        "clusters": {},
    }
    seen: list[str] = []

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(living_plan_mod, "purge_ids", lambda _plan, _ids: 1)
    monkeypatch.setattr(living_plan_mod, "auto_complete_steps", lambda _plan, **_kwargs: [])
    monkeypatch.setattr(living_plan_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: None
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda _plan, _p=None: None)
    monkeypatch.setattr(living_plan_mod, "queue_boundary_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        living_plan_mod,
        "reconcile_plan",
        lambda *_a, **_k: seen.append("reconcile"),
    )

    living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["a"],
        attestation="attest",
        state=None,
    )

    assert seen == []


def test_update_living_plan_after_resolve_reconciles_once_when_invalidated_and_drained(
    monkeypatch,
) -> None:
    plan = {
        "queue_order": ["a"],
        "overrides": {},
        "clusters": {},
    }
    seen: list[tuple[str, object]] = []

    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)

    def _purge(_plan, _ids):
        _plan["queue_order"] = []
        return 1

    monkeypatch.setattr(living_plan_mod, "purge_ids", _purge)
    monkeypatch.setattr(living_plan_mod, "auto_complete_steps", lambda _plan, **_kwargs: [])
    monkeypatch.setattr(living_plan_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: True
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda _plan, _p=None: None)
    monkeypatch.setattr(living_plan_mod, "queue_boundary_ready", lambda *_a, **_k: True)
    monkeypatch.setattr(
        living_plan_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 97.0,
    )
    monkeypatch.setattr(
        living_plan_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", target_strict)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": False, "lifecycle_phase": "execute"},
        )(),
    )

    state = {"subjective_integrity": {"target_score": 97.0}}
    living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["a"],
        attestation="attest",
        state=state,
    )

    assert seen == [
        ("target", state, {}),
        ("reconcile", 97.0),
    ]


def _living_resolve_mocks(monkeypatch, plan, seen):
    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)

    def _purge(_plan, ids):
        _plan["queue_order"] = [
            item for item in _plan["queue_order"] if item not in set(ids)
        ]
        return 1

    monkeypatch.setattr(living_plan_mod, "purge_ids", _purge)
    monkeypatch.setattr(living_plan_mod, "auto_complete_steps", lambda _plan, **_kw: [])
    monkeypatch.setattr(living_plan_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        living_plan_mod, "add_uncommitted_issues", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        living_plan_mod, "invalidate_postflight_scan", lambda *_a, **_k: None
    )
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda _plan, _p=None: None)
    monkeypatch.setattr(
        living_plan_mod,
        "target_strict_for_state",
        lambda state, config=None: 97.0,
    )
    monkeypatch.setattr(
        living_plan_mod,
        "reconcile_plan",
        lambda *_a, **_k: seen.append("reconcile"),
    )
    monkeypatch.setattr(
        living_plan_mod,
        "maybe_append_execution_drain",
        lambda *_a, **_k: seen.append("drain"),
    )
    monkeypatch.setattr(
        living_plan_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: seen.append("planning"),
    )


def _queued_issue(issue_id: str, *, status: str) -> dict:
    return {
        "id": issue_id,
        "detector": "unused",
        "status": status,
        "file": "src/a.py",
        "tier": 1,
        "confidence": "high",
        "summary": issue_id,
        "detail": {},
    }


def test_update_living_plan_reconciles_when_remaining_queued_id_is_closed(
    monkeypatch,
) -> None:
    """A closed queued record left behind must not stall the boundary.

    Resolving ``unused::a`` purges it; ``unused::b`` stays queued but is
    already fixed in state, so the resolve still reconciles and appends
    the execution drain.
    """
    plan = {"queue_order": ["unused::a", "unused::b"], "overrides": {}, "clusters": {}}
    seen: list[str] = []
    _living_resolve_mocks(monkeypatch, plan, seen)
    state = {
        "issues": {
            "unused::a": _queued_issue("unused::a", status="open"),
            "unused::b": _queued_issue("unused::b", status="fixed"),
        }
    }

    living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["unused::a"],
        attestation="attest",
        state=state,
    )

    assert "reconcile" in seen
    assert "drain" in seen


def test_update_living_plan_holds_boundary_for_absent_id_with_unreadable_sibling(
    monkeypatch, tmp_path
) -> None:
    """An absent queued id beside an unreadable sibling state stays held."""
    (tmp_path / "state-rust.json").write_text("not json", encoding="utf-8")
    plan = {
        "queue_order": ["unused::a", "unused::foreign"],
        "overrides": {},
        "clusters": {},
    }
    seen: list[str] = []
    _living_resolve_mocks(monkeypatch, plan, seen)
    state = {"issues": {"unused::a": _queued_issue("unused::a", status="open")}}

    living_plan_mod.update_living_plan_after_resolve(
        args=_args(status="fixed", note="done"),
        all_resolved=["unused::a"],
        attestation="attest",
        state=state,
        state_file=tmp_path / "state.json",
    )

    assert seen == []


def test_update_living_plan_after_resolve_handles_plan_exceptions(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(
        living_plan_mod,
        "load_plan",
        lambda _p=None: (_ for _ in ()).throw(OSError("boom")),
    )
    monkeypatch.setattr(living_plan_mod, "PLAN_LOAD_EXCEPTIONS", (OSError,))

    plan, ctx = living_plan_mod.update_living_plan_after_resolve(
        args=_args(),
        all_resolved=["a"],
        attestation="attest",
    )

    err = capsys.readouterr().err
    assert plan is None
    assert ctx.cluster_name is None
    assert "could not be loaded" in err


def test_step_ref_sets_include_review_hashes_without_hiding_open_refs() -> None:
    state = {
        "work_items": {
            "review::fixed": {
                "status": "fixed",
                "detail": {"summary_hash": "fixed123"},
            },
            "review::open": {
                "status": "open",
                "detail": {"summary_hash": "open456"},
            },
        }
    }

    resolved, open_refs = living_plan_mod._step_ref_sets(state, ["review::fixed"])

    assert resolved == {"review::fixed", "fixed123"}
    assert open_refs == {"review::open", "open456"}


def test_step_ref_sets_hold_quarantined_members() -> None:
    """Kills: a quarantined ref completing a step while the work is held, not fixed."""
    state = {
        "work_items": {
            "review::held": {
                "status": "quarantined",
                "detail": {"summary_hash": "held789"},
            },
        }
    }

    _resolved, open_refs = living_plan_mod._step_ref_sets(state, [])

    assert open_refs == {"review::held", "held789"}


def test_update_living_plan_after_resolve_save_failure_raises_command_error(
    monkeypatch,
) -> None:
    """A plan write failure must not degrade into a warning and exit 0.

    State was already committed by the caller, so returning the plan normally
    would print "Resolved N" against a plan.json that still lists the id —
    the executed-but-unrecorded split transaction.
    """
    from amussis.base.exception_sets import CommandError

    plan = {"queue_order": ["a"], "clusters": {}}
    monkeypatch.setattr(living_plan_mod, "has_living_plan", lambda _p=None: True)
    monkeypatch.setattr(living_plan_mod, "load_plan", lambda _p=None: plan)
    monkeypatch.setattr(living_plan_mod, "save_plan", lambda *_a, **_k: (_ for _ in ()).throw(OSError("readonly")))

    with pytest.raises(CommandError) as exc_info:
        living_plan_mod.update_living_plan_after_resolve(
            args=_args(),
            all_resolved=["a"],
            attestation="attest",
        )

    assert exc_info.value.exit_code == 1
    assert "could not save plan" in str(exc_info.value)
