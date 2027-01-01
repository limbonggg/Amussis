"""Shared argument builders and fake wirings for plan-command tests."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import amussis.app.commands.helpers.patterns as patterns_mod
import amussis.app.commands.plan.override.plan_verbs as override_misc_mod
import amussis.app.commands.plan.override.skip as override_skip_mod
from amussis import state as state_mod
from amussis.base.exception_sets import EXIT_USAGE

_UNSET = object()


def assert_refusal_wrote_nothing(
    excinfo,
    capsys,
    *,
    state_file: Path,
    plan_file: Path,
    state_before: bytes,
    plan_before: bytes,
) -> None:
    assert excinfo.value.exit_code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert state_file.read_bytes() == state_before
    assert plan_file.read_bytes() == plan_before
    assert not plan_file.with_suffix(".json.bak").exists()


def seed_open_review_state() -> tuple[dict, str]:
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    issue = state_mod.make_issue(
        "review",
        "src/example.py",
        "sample-issue",
        tier=1,
        confidence="high",
        summary="sample",
    )
    issue_id = issue["id"]
    state["work_items"][issue_id] = issue
    return state, issue_id


def skip_namespace(
    patterns: list[str],
    *,
    runtime: object = _UNSET,
    reason: str | None = None,
    review_after: int | None = None,
    permanent: bool = False,
    false_positive: bool = False,
    note: str | None = None,
    attest: str | None = None,
    confirm: object = _UNSET,
) -> argparse.Namespace:
    fields: dict[str, Any] = {}
    if runtime is not _UNSET:
        fields["runtime"] = runtime
    fields.update(
        patterns=patterns,
        reason=reason,
        review_after=review_after,
        permanent=permanent,
        false_positive=false_positive,
        note=note,
        attest=attest,
    )
    if confirm is not _UNSET:
        fields["confirm"] = confirm
    return argparse.Namespace(**fields)


def unskip_namespace(patterns: list[str], *, force: bool = False) -> argparse.Namespace:
    return argparse.Namespace(patterns=patterns, force=force)


def resolve_namespace(
    patterns: list[str],
    *,
    runtime: object = _UNSET,
    attest: str | None = None,
    note: str | None = None,
    confirm: bool = False,
    force_resolve: bool = False,
    state: object = None,
    lang: str | None = None,
    path: str = ".",
    exclude: object = None,
) -> argparse.Namespace:
    fields: dict[str, Any] = {"patterns": patterns}
    if runtime is not _UNSET:
        fields["runtime"] = runtime
    fields.update(
        attest=attest,
        note=note,
        confirm=confirm,
        force_resolve=force_resolve,
        state=state,
        lang=lang,
        path=path,
        exclude=exclude,
    )
    return argparse.Namespace(**fields)


def _reconcile_result() -> SimpleNamespace:
    return SimpleNamespace(lifecycle_phase_changed=True, lifecycle_phase="execute")


def _append_then(records: list[Any], entry: object, value: Any) -> Any:
    records.append(entry)
    return value


def _patch_reconcile_observation(
    monkeypatch,
    module: Any,
    *,
    seen: list[Any],
    target_strict: float,
) -> None:
    monkeypatch.setattr(
        module,
        "target_strict_for_state",
        lambda state, config=None: _append_then(
            seen, ("target", state, config), target_strict
        ),
    )
    monkeypatch.setattr(
        module,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: _append_then(
            seen,
            ("reconcile", _state, target_strict),
            _reconcile_result(),
        ),
    )


def patch_plan_skip_command(
    monkeypatch,
    *,
    runtime: object,
    plan: dict,
    fresh_state: dict,
    skip_items: Callable[..., int] | None = None,
    invalidate_postflight_scan: bool = False,
    seen: list[tuple[str, object, object]] | None = None,
    target_strict: float = 91.0,
) -> None:
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1"],
    )
    monkeypatch.setattr(
        override_skip_mod, "_apply_state_skip_resolution", lambda **_k: None
    )
    monkeypatch.setattr(
        override_skip_mod,
        "skip_items",
        skip_items if skip_items is not None else (lambda *_a, **_k: 1),
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod,
        "invalidate_postflight_scan",
        lambda *_a, **_k: invalidate_postflight_scan,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    monkeypatch.setattr(override_skip_mod, "print_agent_guidance", lambda _msg: None)
    if seen is not None:
        _patch_reconcile_observation(
            monkeypatch, override_skip_mod, seen=seen, target_strict=target_strict
        )


def patch_unskip_without_reconcile(
    monkeypatch,
    *,
    runtime: object,
    plan: dict,
    fresh_state: dict,
) -> None:
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1"],
    )
    monkeypatch.setattr(
        override_skip_mod,
        "unskip_items",
        lambda *_a, **_k: (1, ["i1"], []),
    )
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, ids, _status: ids,
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )


def patch_unskip_command(
    monkeypatch,
    *,
    runtime: object,
    plan: dict,
    fresh_state: dict,
    seen: list[tuple[str, object, object]],
    target_strict: float,
) -> None:
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1"],
    )
    monkeypatch.setattr(
        override_skip_mod,
        "unskip_items",
        lambda *_a, **_k: (1, ["i1"], []),
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "invalidate_postflight_scan",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    _patch_reconcile_observation(
        monkeypatch, override_skip_mod, seen=seen, target_strict=target_strict
    )


def patch_backlog_command(
    monkeypatch,
    *,
    runtime: object,
    plan: dict,
    fresh_state: dict,
    seen: list[tuple[str, object, object]],
    target_strict: float,
) -> None:
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1"],
    )
    monkeypatch.setattr(override_skip_mod, "backlog_items", lambda *_a, **_k: ["i1"])
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod,
        "invalidate_postflight_scan",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    _patch_reconcile_observation(
        monkeypatch, override_skip_mod, seen=seen, target_strict=target_strict
    )


def patch_cluster_skip_command(
    monkeypatch,
    *,
    state: dict,
    plan: dict,
    members: list[str],
    calls: list[tuple[str, list[str]]],
) -> None:
    monkeypatch.setattr(
        override_skip_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state, state_path=None),
    )
    monkeypatch.setattr(override_skip_mod, "require_issue_inventory", lambda _: True)
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(patterns_mod, "_collect_queue_ids", lambda *_a: set(members))
    monkeypatch.setattr(
        override_skip_mod, "_validate_temporary_skip_confirmation", lambda **_: True
    )
    monkeypatch.setattr(
        override_skip_mod, "_validate_skip_requirements", lambda **_: True
    )
    monkeypatch.setattr(
        override_skip_mod,
        "_apply_state_skip_resolution",
        lambda **kwargs: calls.append(("state", kwargs["issue_ids"])),
    )

    def skip(_plan, ids, **_kwargs):
        calls.append(("plan", ids))
        return len(ids)

    monkeypatch.setattr(override_skip_mod, "skip_items", skip)
    monkeypatch.setattr(
        override_skip_mod, "append_log_entry", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(
        override_skip_mod,
        "invalidate_postflight_scan",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "_save_skip_plan_state",
        lambda *, mutate, **_kwargs: mutate(state, plan),
    )


def patch_reopen_command(
    monkeypatch,
    *,
    state_data: dict,
    plan: dict,
    resolve_issues: Callable[..., list[str]],
    plan_file: Path | None = None,
    seen: list[tuple[str, object, object]] | None = None,
    target_strict: float = 94.0,
    invalidate_postflight_scan: bool | None = None,
) -> None:
    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(override_misc_mod, "load_state", lambda _path: state_data)
    monkeypatch.setattr(
        override_misc_mod,
        "_plan_file_for_state",
        lambda _path: plan_file or Path("state.plan.json"),
    )
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(override_misc_mod, "resolve_issues", resolve_issues)
    monkeypatch.setattr(
        override_misc_mod, "purge_uncommitted_ids", lambda *_a, **_k: None
    )
    monkeypatch.setattr(override_misc_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_misc_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(state_data, plan),
    )
    if invalidate_postflight_scan is not None:
        monkeypatch.setattr(
            override_misc_mod,
            "invalidate_postflight_scan",
            lambda *_a, **_k: invalidate_postflight_scan,
        )
    if seen is not None:
        _patch_reconcile_observation(
            monkeypatch, override_misc_mod, seen=seen, target_strict=target_strict
        )
