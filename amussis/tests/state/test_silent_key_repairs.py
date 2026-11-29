"""The four integrity/coverage keys and scan-history fields record repairs.

Regression coverage for silent coercion: a corrupt ``scan_coverage``,
``score_confidence``, ``scoring_integrity``, ``subjective_integrity`` or
``scan_history[i]`` field used to be emptied with no report entry, so the
load path neither quarantined nor warned. Every shape repair must be visible
in :class:`RepairReport` — the module's own invariant.
"""

from __future__ import annotations

import json

import pytest

from amussis.engine._state.schema import (
    RepairReport,
    ensure_state_defaults,
)
from amussis.state_io import load_state


def test_four_integrity_keys_are_recorded_in_the_repair_report() -> None:
    report = RepairReport()
    state = {
        "scan_coverage": "x",
        "score_confidence": 7,
        "scoring_integrity": [],
        "subjective_integrity": None,
    }

    ensure_state_defaults(state, report=report)

    for key in (
        "scan_coverage",
        "score_confidence",
        "scoring_integrity",
        "subjective_integrity",
    ):
        assert state[key] == {}
    assert set(report.replaced) >= {
        "scan_coverage",
        "score_confidence",
        "scoring_integrity",
        "subjective_integrity",
    }
    assert report.changed()


def test_scan_history_field_repairs_are_recorded() -> None:
    report = RepairReport()
    state = {
        "scan_history": [
            {
                "subjective_integrity": "broken",
                "dimension_scores": "also-broken",
            },
            {"subjective_integrity": {"ok": True}, "dimension_scores": {"d": 1}},
        ]
    }

    ensure_state_defaults(state, report=report)

    entry = state["scan_history"][0]
    assert entry["subjective_integrity"] is None
    assert entry["dimension_scores"] == {}
    fixed_fields = {field for _, field in report.fields_fixed}
    assert fixed_fields >= {"subjective_integrity", "dimension_scores"}
    # The healthy second entry was left untouched.
    assert state["scan_history"][1]["subjective_integrity"] == {"ok": True}


def test_backup_recovery_repair_is_reported_and_preserved(tmp_path, capsys) -> None:
    state_path = tmp_path / "state.json"
    backup = tmp_path / "state.json.bak"
    # Primary is unparseable; the backup is parseable but needs a shape repair.
    state_path.write_bytes(b"{not json")
    backup.write_text(json.dumps({"version": 3, "stats": "broken"}))

    state = load_state(state_path)

    assert state["stats"] == {}
    err = capsys.readouterr().err
    # The backup's own repair reaches stderr, not only the log.
    assert "state file repaired" in err.lower()
    assert "loaded from backup" in err.lower()
    # The backup's pre-repair bytes are preserved under its own name.
    backup_copies = list(tmp_path.glob("state.json.bak.corrupted*"))
    assert len(backup_copies) == 1
    assert json.loads(backup_copies[0].read_text())["stats"] == "broken"
