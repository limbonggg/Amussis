"""Real resolve preflight refuses forward-incompatible previews before locking."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import pytest

import amussis.app.commands.resolve.cmd as resolve_mod
from amussis.app.commands.resolve.plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
)
from amussis.base.exception_sets import ForwardIncompatibleWriteRefused
from amussis.engine.contracts.issues import make_issue
from amussis.engine.plan_state import PLAN_VERSION, empty_plan
from amussis.engine.state_api import (
    current_state_version,
    empty_state,
    load_state_preview,
)

_TARGET = "unused_import::src/sample.py::sample"
_FUTURE = "unused_import::src/sample.py::future"
_NOTE = "Refactored the module to use proper dependency injection patterns"
_ATTEST = "I have actually fixed this and I am not gaming the score."


def _state_with_issue(
    issue_id: str,
    *,
    version: int | None = None,
    plan_version: int = PLAN_VERSION,
) -> dict:
    state = empty_state()
    state["version"] = current_state_version() if version is None else version
    issue = make_issue(
        "unused_import",
        "src/sample.py",
        issue_id.rsplit("::", 1)[-1],
        tier=1,
        confidence="high",
        summary="sample finding",
    )
    state["work_items"] = {issue["id"]: issue}
    state["issues"] = state["work_items"]
    plan = empty_plan()
    plan["version"] = plan_version
    plan["queue_order"] = [issue["id"]]
    state["plan"] = plan
    return state


def _write_json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


def _snapshot(root: Path) -> dict[str, tuple[str, bytes | str | None]]:
    entries: dict[str, tuple[str, bytes | str | None]] = {}
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        current_path = Path(current)
        for name in sorted([*dirs, *files]):
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                entries[relative] = ("link", os.readlink(path))
            elif path.is_dir():
                entries[relative] = ("dir", None)
            else:
                entries[relative] = ("file", path.read_bytes())
    return entries


def _args() -> argparse.Namespace:
    return argparse.Namespace(
        patterns=[_TARGET],
        status="fixed",
        verdict=None,
        verdict_reason=None,
        note=_NOTE,
        attest=_ATTEST,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )


@pytest.mark.parametrize(
    "layout",
    ["future-primary-state", "future-primary-plan", "future-sibling-plan"],
)
def test_resolve_refuses_forward_incompatible_preview_before_locking(
    tmp_path: Path, monkeypatch, layout: str
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    state_file = root / ".amussis" / "state.json"
    if layout == "future-primary-state":
        _write_json(
            state_file,
            _state_with_issue(_TARGET, version=current_state_version() + 1),
        )
    elif layout == "future-primary-plan":
        _write_json(
            state_file,
            _state_with_issue(_TARGET, plan_version=PLAN_VERSION + 1),
        )
    else:
        _write_json(state_file, _state_with_issue(_TARGET))
        _write_json(
            state_file.with_name("state-python.json"),
            _state_with_issue(_FUTURE, plan_version=PLAN_VERSION + 1),
        )

    preview = load_state_preview(state_file)
    assert preview.get("_forward_incompatible") is True
    assert _TARGET in preview["work_items"]
    before = _snapshot(root)

    monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)
    monkeypatch.setattr(
        resolve_mod,
        "load_resolve_plan_access",
        lambda: ResolvePlanAccess(
            plan=None,
            degraded=False,
            error_kind=None,
            warning_state=DegradedPlanWarningState(),
        ),
    )
    monkeypatch.setattr(
        resolve_mod,
        "mutate_state_or_exit",
        lambda *_a, **_k: pytest.fail("preflight reached the state write door"),
    )

    with pytest.raises(ForwardIncompatibleWriteRefused) as exc_info:
        resolve_mod.cmd_resolve(_args())

    error = exc_info.value
    assert error.exit_code == 3
    assert error.code == "forward-incompatible-write"
    assert "Refusing to overwrite" in error.message
    assert str(state_file) in error.message
    assert _snapshot(root) == before
    assert not list((root / ".amussis").glob("*.lock"))


def test_preflight_real_resolve_refuses_forward_marker_before_guards(
    tmp_path: Path, monkeypatch
) -> None:
    state_file = tmp_path / "state.json"
    _write_json(
        state_file,
        _state_with_issue(_TARGET, plan_version=PLAN_VERSION + 1),
    )
    state = load_state_preview(state_file)
    assert state.get("_forward_incompatible") is True
    monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)
    monkeypatch.setattr(
        resolve_mod,
        "require_triage_current_or_exit",
        lambda **_kwargs: pytest.fail("triage guard ran on a forward document"),
    )
    monkeypatch.setattr(
        resolve_mod,
        "_check_queue_order_guard",
        lambda *_a, **_kwargs: pytest.fail("queue guard ran on a forward document"),
    )

    with pytest.raises(ForwardIncompatibleWriteRefused) as exc_info:
        resolve_mod.preflight_real_resolve(state, _args())

    assert exc_info.value.exit_code == 3
    assert exc_info.value.code == "forward-incompatible-write"
