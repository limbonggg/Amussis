"""M4: repairable shape corruption must not wipe history silently.

``ensure_state_defaults`` replaces a malformed collection with an empty one.
That is destructive, so it is recorded in ``RepairReport``; the load path then
quarantines the pre-repair bytes and tells the user what went away and where
the copy is.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from amussis.base.repair import discarded_shape
from amussis.engine._state.schema import CURRENT_VERSION, normalize_and_repair
from amussis.state_io import load_state


def _item(item_id: str) -> dict[str, Any]:
    return {
        "id": item_id,
        "detector": "unused_import",
        "tier": 2,
        "status": "open",
        "file": "a.py",
        "confidence": "high",
        "summary": "s",
    }


def _write(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload))


def _quarantined(tmp_path: Path) -> list[Path]:
    return sorted(tmp_path.glob("state.json.corrupted*"))


def test_non_dict_work_items_is_reported_and_quarantined(tmp_path, capsys):
    path = tmp_path / "state.json"
    _write(
        path,
        {
            "version": CURRENT_VERSION,
            "work_items": [_item("a"), _item("b")],
        },
    )

    state = load_state(path)

    assert state["work_items"] == {}
    quarantined = _quarantined(tmp_path)
    assert quarantined
    assert '"work_items": [' in quarantined[0].read_text()
    stderr = capsys.readouterr().err
    assert "work_items" in stderr
    assert "list with 2 entries discarded" in stderr
    assert str(quarantined[0]) in stderr


def test_non_list_scan_history_is_reported_and_quarantined(tmp_path, capsys):
    path = tmp_path / "state.json"
    _write(
        path,
        {
            "version": CURRENT_VERSION,
            "work_items": {"a": _item("a")},
            "scan_history": {"2026-01-01T00:00:00+00:00": {"overall_score": 91}},
        },
    )

    state = load_state(path)

    assert state["scan_history"] == []
    # The rest of the document survives; only the malformed key is replaced.
    assert "a" in state["work_items"]
    quarantined = _quarantined(tmp_path)
    assert quarantined
    stderr = capsys.readouterr().err
    assert "scan_history" in stderr
    assert "dict with 1 entry discarded" in stderr
    assert str(quarantined[0]) in stderr


def test_scalar_scan_history_does_not_quarantine_the_whole_document(tmp_path, capsys):
    """A non-iterable history used to raise and take the whole file with it."""
    path = tmp_path / "state.json"
    _write(
        path,
        {
            "version": CURRENT_VERSION,
            "work_items": {"a": _item("a")},
            "scan_history": 7,
        },
    )

    state = load_state(path)

    assert "a" in state["work_items"]
    assert state["scan_history"] == []
    stderr = capsys.readouterr().err
    assert "scan_history" in stderr
    assert "int discarded" in stderr
    assert _quarantined(tmp_path)


def test_non_dict_stats_is_recorded_in_the_report():
    report = normalize_and_repair(
        {
            "version": CURRENT_VERSION,
            "work_items": {},
            "stats": [1, 2, 3],
        }
    )

    assert report.changed()
    assert report.replaced["stats"] == "list with 3 entries discarded"
    assert "stats" in report.summary()
    assert "3 entries" in report.summary()

@pytest.mark.parametrize("value", [{"k": 1}, "junk", 5, None])
def test_non_list_attestation_log_is_repaired_and_reported(value) -> None:
    """F3: ``attestation_log`` was the one container the normalizer missed.

    ``suppress`` does ``state.setdefault("attestation_log", []).append(...)``,
    so a persisted dict/str/null raised ``AttributeError`` *after* the config
    had already been saved: the config said "suppressed", the state recorded
    nothing.
    """
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "attestation_log": value,
    }

    report = normalize_and_repair(state)

    assert state["attestation_log"] == []
    assert report.replaced["attestation_log"] == discarded_shape(value)
    assert "attestation_log" in report.summary()

def test_persisted_attestation_log_dict_loads_and_accepts_an_append(
    tmp_path, capsys
) -> None:
    """End-to-end: the suppress-shaped append works after a repaired load."""
    path = tmp_path / "state.json"
    _write(
        path,
        {
            "version": CURRENT_VERSION,
            "work_items": {"a": _item("a")},
            "attestation_log": {"k": 1},
        },
    )

    state = load_state(path)

    assert state["attestation_log"] == []
    state.setdefault("attestation_log", []).append({"command": "suppress"})
    assert state["attestation_log"] == [{"command": "suppress"}]
    # The rest of the document survives, and the repair is not silent.
    assert "a" in state["work_items"]
    assert "attestation_log" in capsys.readouterr().err
    assert _quarantined(tmp_path)


def test_history_loss_is_one_visible_line_with_the_copy_path(tmp_path, capsys):
    path = tmp_path / "state.json"
    _write(
        path,
        {
            "version": CURRENT_VERSION,
            "work_items": {},
            "scan_history": {
                "2026-01-01": {"overall_score": 90},
                "2026-01-02": {"overall_score": 91},
                "2026-01-03": {"overall_score": 92},
            },
        },
    )

    load_state(path)

    lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "scan_history" in lines[0]
    assert "dict with 3 entries discarded" in lines[0]
    assert str(_quarantined(tmp_path)[0]) in lines[0]
