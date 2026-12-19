"""Unhashable skip kinds degrade as validation errors, never crash the load.

``validate_plan`` tested ``kind not in VALID_SKIP_KINDS`` before checking that
the value was a string.  A hand-edited ``{"kind": {}}`` or ``{"kind": []}``
then raised ``TypeError: unhashable type``.  ``TypeError`` is intentionally
absent from ``PLAN_LOAD_EXCEPTIONS`` (it would hide programming errors), so the
raw exception escaped every plan/state command instead of the existing
backup/quarantine/fresh-start degradation.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from amussis.base.discovery.backup_rotation import backup_path
from amussis.engine._plan.persistence import resolve_plan_load_status
from amussis.engine.contracts.plan_types import PLAN_VERSION
from amussis.engine._plan.schema import (
    empty_plan,
    validate_plan,
)


def _plan_with_kind(kind: Any) -> dict[str, Any]:
    return {
        "version": PLAN_VERSION,
        "queue_order": [],
        "skipped": {"iss1": {"kind": kind}},
    }


@pytest.mark.parametrize("kind", [{}, []])
def test_validate_plan_raises_value_error_for_unhashable_skip_kind(
    kind: Any,
) -> None:
    with pytest.raises(ValueError) as excinfo:
        validate_plan(_plan_with_kind(kind))

    message = str(excinfo.value)
    assert "Invalid skip kind" in message
    assert "iss1" in message
    assert repr(kind) in message


@pytest.mark.parametrize("kind", [{}, []])
def test_unhashable_skip_kind_degrades_to_a_fresh_plan(tmp_path, kind: Any) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(_plan_with_kind(kind)), encoding="utf-8")

    status = resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.error_kind == "ValueError"
    assert status.recovery == "fresh_start"
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    assert status.plan["skipped"] == {}


def test_unhashable_skip_kind_recovers_the_last_good_backup(tmp_path) -> None:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(_plan_with_kind({"nested": "object"})), encoding="utf-8")
    backup = empty_plan()
    backup["queue_order"] = ["last-good"]
    backup_path(path).write_text(json.dumps(backup), encoding="utf-8")

    status = resolve_plan_load_status(path)

    assert status.degraded is True
    assert status.error_kind == "ValueError"
    assert status.recovery == "backup"
    assert status.plan is not None
    assert status.plan["queue_order"] == ["last-good"]


@pytest.mark.parametrize("kind", [{}, []])
def test_state_command_degrades_instead_of_tracebacking(
    tmp_path, monkeypatch, capsys, kind: Any
) -> None:
    """End to end: a state command probing the corrupt plan degrades cleanly.

    ``load_state`` probes the plan on its return paths, so before the guard
    the raw ``TypeError`` escaped ``cli.main`` as an uncaught traceback — the
    command never ran at all.  With the guard the plan degrades to a fresh
    start, the warning is actionable, and the command completes.
    """
    from amussis import cli
    from amussis.engine._state.schema import empty_state

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    issue_id = "review::src/app.rs::ownership"
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["work_items"][issue_id] = {
        "id": issue_id,
        "status": "open",
        "detector": "review",
        "file": "src/app.rs",
        "summary": "ownership defect",
        "confidence": "high",
        "tier": 3,
        "detail": {"dimension": "design_coherence"},
    }
    state.pop("plan", None)  # the sibling plan.json stays authoritative
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    (state_dir / "plan.json").write_text(
        json.dumps(_plan_with_kind(kind)), encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["amussis", "--lang", "rust", "status"])

    cli.main()

    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "degraded" in combined.lower()
    assert "Traceback" not in combined
    assert "TypeError" not in combined
