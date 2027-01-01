"""Shared workflow-resolution wiring for plan-command tests."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
import amussis.app.commands.plan.override.resolve_workflow_guard as resolve_workflow_guard_mod
import amussis.engine._plan.operations.workflow_resolution as workflow_resolution_mod


def _append_then(records: list[Any], entry: object, value: Any) -> Any:
    records.append(entry)
    return value


def workflow_resolve_args(**overrides: Any) -> argparse.Namespace:
    fields: dict[str, Any] = {
        "force_resolve": False,
        "state": None,
        "lang": None,
        "path": ".",
        "exclude": None,
    }
    fields.update(overrides)
    return argparse.Namespace(**fields)


def patch_workflow_resolution(
    monkeypatch,
    plan: dict,
    calls: list[tuple[str, list[str]]],
    *,
    auto_complete_messages: list[str] | None = None,
    patch_queue_boundary_ready: bool = False,
) -> None:
    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda **_kwargs: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda plan, ids: calls.append(("purge", list(ids))),
    )
    messages = list(auto_complete_messages or [])
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: list(messages),
    )
    recorder = lambda *_a, **_k: calls.append(("log", []))
    monkeypatch.setattr(resolve_workflow_mod, "append_log_entry", recorder)
    monkeypatch.setattr(workflow_resolution_mod, "append_log_entry", recorder)
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(resolve_workflow_mod, "state_path", lambda _args: None)
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod, "load_state", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(resolve_workflow_guard_mod, "load_state_preview", lambda _path: {})
    monkeypatch.setattr(
        resolve_workflow_mod,
        "collect_known_issue_ids",
        lambda *_a, **_k: (None, False),
    )
    if patch_queue_boundary_ready:
        monkeypatch.setattr(
            resolve_workflow_mod,
            "queue_boundary_ready",
            lambda *_a, **_k: False,
        )


def resolve_workflow_case(
    monkeypatch,
    plan: dict,
    calls: list[tuple[str, list[str]]],
    *,
    synthetic_ids: list[str],
    note: str | None = None,
    auto_complete_messages: list[str] | None = None,
) -> Any:
    patch_workflow_resolution(
        monkeypatch,
        plan,
        calls,
        auto_complete_messages=auto_complete_messages,
        patch_queue_boundary_ready=True,
    )
    return resolve_workflow_mod.resolve_workflow_patterns(
        workflow_resolve_args(),
        synthetic_ids=synthetic_ids,
        real_patterns=[],
        note=note,
    )


def patch_workflow_plan_refusal(
    monkeypatch,
    plan: dict,
    calls: list[tuple[str, list[str]]],
    *,
    blocked_triage: bool | dict[str, list[str]] = False,
    auto_complete_messages: list[str] | None = None,
    queue_boundary_ready: bool | None = None,
) -> None:
    """Stub workflow-resolution seams for refusal tests.

    Passing a mapping installs those blocked stages; the legacy boolean form
    stubs ``blocked_triage_stages`` to an empty mapping.
    """
    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda **_kwargs: plan)
    if isinstance(blocked_triage, dict):
        blocked = dict(blocked_triage)
        monkeypatch.setattr(
            resolve_workflow_mod, "blocked_triage_stages", lambda _plan: blocked
        )
    else:
        monkeypatch.setattr(
            resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {}
        )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    messages = list(auto_complete_messages or [])
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: list(messages),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    if queue_boundary_ready is not None:
        monkeypatch.setattr(
            resolve_workflow_mod,
            "queue_boundary_ready",
            lambda *_a, **_k: queue_boundary_ready,
        )


def assert_workflow_resolved(capsys, outcome, calls, *, issue_id: str) -> None:
    assert outcome.status == "handled"
    assert ("purge", [issue_id]) in calls
    assert f"Resolved: {issue_id}" in capsys.readouterr().out


def run_resolved_workflow_case(
    monkeypatch,
    plan: dict,
    *,
    issue_id: str,
    capsys=None,
):
    calls: list[tuple[str, list[str]]] = []
    outcome = resolve_workflow_case(
        monkeypatch, plan, calls, synthetic_ids=[issue_id]
    )
    if capsys is not None:
        assert_workflow_resolved(capsys, outcome, calls, issue_id=issue_id)
    else:
        assert outcome.status == "handled"
        assert ("purge", [issue_id]) in calls
    return outcome, calls


def patch_workflow_pending_refusal(
    monkeypatch, plan: dict, calls: list[str]
) -> None:
    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda **_kwargs: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda *_a, **_k: calls.append("purge"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "save_plan",
        lambda *_a, **_k: calls.append("save"),
    )


def _patch_seams(monkeypatch, module: Any, **seams: Any) -> None:
    for name, replacement in seams.items():
        monkeypatch.setattr(module, name, replacement)


def patch_workflow_plan_refusal_string_calls(
    monkeypatch, plan: dict, calls: list[str]
) -> None:
    _patch_seams(
        monkeypatch,
        workflow_resolution_mod,
        purge_ids=lambda *_a, **_k: calls.append("purge"),
        auto_complete_steps=lambda *_a, **_k: _append_then(calls, "steps", []),
    )
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod,
        load_plan=lambda **_kwargs: plan,
        append_log_entry=lambda *_a, **_k: calls.append("log"),
        save_plan=lambda *_a, **_k: calls.append("save"),
        queue_boundary_ready=lambda *_a, **_k: _append_then(
            calls, "boundary_ready", True
        ),
        state_path=lambda _args: Path("state.json"),
        collect_known_issue_ids=lambda *_a, **_k: _append_then(
            calls, "known_ids", (set(), False)
        ),
        has_open_review_issues=lambda *_a, **_k: _append_then(
            calls, "open_review", False
        ),
        reconcile_plan=lambda *_a, **_k: calls.append("reconcile"),
        maybe_append_execution_drain=lambda *_a, **_k: calls.append("drain"),
        maybe_append_entered_planning=lambda *_a, **_k: calls.append("planning"),
    )
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod.state_mod,
        load_state=lambda _path: _append_then(calls, "load_state", {}),
    )


def patch_workflow_creation_reconcile(
    monkeypatch, plan: dict, state_data: dict, seen: list[object]
) -> None:
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod,
        load_plan=lambda **_kwargs: plan,
        blocked_triage_stages=lambda _plan: {},
        save_plan=lambda *_a, **_k: seen.append("save"),
        state_path=lambda _args: Path("state.json"),
        collect_known_issue_ids=lambda *_a, **_k: (set(), False),
        append_log_entry=lambda *_a, **_k: None,
        queue_boundary_ready=lambda *_a, **_k: True,
        has_open_review_issues=lambda *_a, **_k: True,
        target_strict_for_state=lambda state, config=None: _append_then(
            seen, ("target", state, config), 96.0
        ),
        reconcile_plan=lambda _plan, _state, *, target_strict: _append_then(
            seen,
            (
                "reconcile",
                list(_plan.get("queue_order", [])),
                target_strict,
                _plan.get("refresh_state", {}).get("workflow_plan_just_resolved"),
            ),
            SimpleNamespace(
                lifecycle_phase_changed=False, lifecycle_phase="triage"
            ),
        ),
    )
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod.state_mod,
        load_state=lambda _path: state_data,
    )
    monkeypatch.setattr(resolve_workflow_guard_mod, "load_state_preview", lambda _path: state_data)


def patch_workflow_closed_queue_reconcile(
    monkeypatch,
    plan: dict,
    state_data: dict,
    state_file: Path,
    seen: list[object],
) -> None:
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod,
        load_plan=lambda **_kwargs: plan,
        blocked_triage_stages=lambda _plan: {},
        save_plan=lambda *_a, **_k: None,
        state_path=lambda _args: state_file,
        append_log_entry=lambda *_a, **_k: None,
        has_open_review_issues=lambda *_a, **_k: True,
        target_strict_for_state=lambda state, config=None: 96.0,
        reconcile_plan=lambda _plan, _state, *, target_strict, **_k: seen.append(
            ("reconcile", list(_plan.get("queue_order", [])))
        ),
        maybe_append_execution_drain=lambda *_a, **_k: seen.append("drain"),
        maybe_append_entered_planning=lambda *_a, **_k: seen.append("planning"),
    )
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod.state_mod,
        load_state=lambda _path: state_data,
    )
    monkeypatch.setattr(resolve_workflow_guard_mod, "load_state_preview", lambda _path: state_data)


def patch_workflow_absent_sibling_reconcile(
    monkeypatch,
    plan: dict,
    state_data: dict,
    state_file: Path,
    seen: list[object],
) -> None:
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod,
        load_plan=lambda **_kwargs: plan,
        blocked_triage_stages=lambda _plan: {},
        save_plan=lambda *_a, **_k: None,
        state_path=lambda _args: state_file,
        append_log_entry=lambda *_a, **_k: None,
        reconcile_plan=lambda *_a, **_k: seen.append("reconcile"),
        maybe_append_execution_drain=lambda *_a, **_k: seen.append("drain"),
    )
    _patch_seams(
        monkeypatch,
        resolve_workflow_mod.state_mod,
        load_state=lambda _path: state_data,
    )
    monkeypatch.setattr(resolve_workflow_guard_mod, "load_state_preview", lambda _path: state_data)
