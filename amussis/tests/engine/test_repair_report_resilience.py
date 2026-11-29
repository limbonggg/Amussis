"""A load diagnostic must never be able to fail the load.

The repair report is written to stderr from inside the load's own failure
guard. With stderr closed (``amussis ... 2>&1 | head``) that write raises
``BrokenPipeError``/``ValueError``; the guard caught it, so it looked exactly
like a load failure. A plan that had just been repaired was thrown away in
favour of the backup or ``fresh_start`` — and the next save overwrote the
repaired document with an empty one. The state layer had the same hole on its
backup path, where the backup's repair report sat inside the
``except (..., ValueError, ...)`` guard.

The fix wraps only the emission, so these tests also pin the other half of the
contract: a genuine load error still reaches the recovery logic, and a working
stderr still gets the warning.
"""

from __future__ import annotations

import json
import sys

from amussis.engine._plan import persistence as plan_persistence
from amussis.engine._state import persistence as state_persistence
from amussis.engine._state.schema import CURRENT_VERSION

# ``queue_order`` as a string is a container repair: it is replaced with ``[]``
# and reported, which is what puts the load on the repair-report path.
_NEEDS_REPAIR_PLAN = {
    "version": 8,
    "queue_order": "not-a-list",
    "plan_start_scores": {"strict": 3.5},
}


class _DeadStderr:
    """stderr whose every write fails, the way a closed pipe does."""

    def write(self, _text: str) -> int:
        raise ValueError("I/O operation on closed file")

    def flush(self) -> None:
        raise ValueError("I/O operation on closed file")


def test_plan_repair_survives_a_failing_stderr(tmp_path, monkeypatch) -> None:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(_NEEDS_REPAIR_PLAN), encoding="utf-8")
    monkeypatch.setattr(sys, "stderr", _DeadStderr())

    status = plan_persistence.resolve_plan_load_status(plan_file)

    # The repaired plan is the product; the warning about it is a courtesy.
    assert status.recovery is None
    assert status.degraded is False
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    assert status.plan["plan_start_scores"] == {"strict": 3.5}
    # The repair itself still ran, and its forensic copy still exists.
    assert list(tmp_path.glob("plan.json.corrupted*"))


def test_state_backup_recovery_survives_a_failing_stderr(tmp_path, monkeypatch) -> None:
    state_path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    state_path.write_bytes(b"{not json")
    # Parseable backup that needs a shape repair, so loading it reports.
    backup.write_text(
        json.dumps(
            {
                "version": CURRENT_VERSION,
                "stats": "broken",
                "scan_count": 7,
                "last_scan": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "stderr", _DeadStderr())

    state = state_persistence.load_state(state_path)

    # The backup's repaired payload survives even though reporting it did not.
    assert state["scan_count"] == 7
    assert state["stats"] == {}
    assert state["version"] == CURRENT_VERSION


def test_repair_warning_still_reaches_a_working_stderr(tmp_path, capsys) -> None:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(_NEEDS_REPAIR_PLAN), encoding="utf-8")

    status = plan_persistence.resolve_plan_load_status(plan_file)

    assert status.recovery is None
    assert "plan file repaired" in capsys.readouterr().err.lower()


def test_state_backup_repair_warning_still_reaches_a_working_stderr(
    tmp_path, capsys
) -> None:
    state_path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    state_path.write_bytes(b"{not json")
    backup.write_text(
        json.dumps({"version": CURRENT_VERSION, "stats": "broken", "scan_count": 7}),
        encoding="utf-8",
    )

    state = state_persistence.load_state(state_path)

    err = capsys.readouterr().err.lower()
    assert state["scan_count"] == 7
    assert "state file repaired" in err
    assert "loaded from backup" in err


def test_a_real_load_error_still_reaches_recovery_with_a_dead_stderr(
    tmp_path, monkeypatch
) -> None:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(sys, "stderr", _DeadStderr())

    status = plan_persistence.resolve_plan_load_status(plan_file)

    # Only the emission is guarded: the parse failure is still a load failure.
    assert status.recovery == "fresh_start"
    assert status.error_kind == "JSONDecodeError"
    assert status.plan is not None
    assert status.plan["queue_order"] == []
