"""Schema contract for the optional review-evidence state keys.

``dimension_coverage`` and ``runner_usage`` are additive optional keys, so the
state version stays put. The loader must still repair persisted corruption:
every surface that reads coverage trusts ``files_read``/``files_expected``, and
a wrong shape there cannot be coerced without inventing a measurement.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis import state as state_mod
from amussis.engine._state.schema import (
    CURRENT_VERSION,
    normalize_and_repair,
)
from amussis.state_io import load_state


def _coverage_entry(**overrides) -> dict:
    entry = {
        "files_read": ["src/a.py"],
        "expected_evidence_files": ["src/a.py", "src/b.py"],
        "files_expected": 4,
        "self_reported": True,
        "imported_at": "2026-12-08T00:00:00+00:00",
        "reviewed_scan_count": 2,
    }
    entry.update(overrides)
    return entry


def test_valid_evidence_roundtrips_through_save_and_load(tmp_path: Path):
    state = state_mod.empty_state()
    state["dimension_coverage"] = {"naming_quality": _coverage_entry()}
    state["runner_usage"] = {
        "Naming batch": {
            "model": "claude",
            "tokens_in": 10,
            "tokens_out": 20,
            "wall_seconds": 1.5,
            "imported_at": "2026-12-08T00:00:00+00:00",
        }
    }
    state_file = tmp_path / "state.json"

    state_mod.save_state(state, state_file)
    loaded = load_state(state_file)

    assert loaded["dimension_coverage"] == {
        "naming_quality": _coverage_entry()
    }
    assert loaded["runner_usage"] == state["runner_usage"]
    assert loaded["version"] == CURRENT_VERSION


def test_valid_evidence_is_not_reported_as_repaired():
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {"naming_quality": _coverage_entry()},
        "runner_usage": {"batch": {"model": "m"}},
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {"naming_quality": _coverage_entry()}
    assert state["runner_usage"] == {"batch": {"model": "m"}}
    assert not any(key.startswith("dimension_coverage") for key in report.replaced)
    assert not any(key.startswith("runner_usage") for key in report.replaced)


@pytest.mark.parametrize(
    ("raw", "description"),
    [([], "list with 0 entries discarded"), (5, "int discarded"), ("x", "str discarded")],
)
def test_wrong_top_level_shape_is_replaced_and_reported(raw, description):
    report = normalize_and_repair(
        {
            "version": CURRENT_VERSION,
            "work_items": {},
            "dimension_coverage": raw,
            "runner_usage": raw,
        }
    )

    assert report.replaced["dimension_coverage"] == description
    assert report.replaced["runner_usage"] == description


def test_non_object_coverage_entry_is_dropped_and_reported():
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {"naming_quality": 5},
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {}
    assert report.replaced["dimension_coverage.naming_quality"] == "int discarded"


@pytest.mark.parametrize(
    "files_read",
    [None, "src/a.py", {"src/a.py": True}, ["src/a.py", 5], 5],
)
def test_bad_files_read_drops_the_whole_entry(files_read):
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {
            "naming_quality": _coverage_entry(files_read=files_read),
        },
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {}
    assert "dimension_coverage.naming_quality" in report.replaced


@pytest.mark.parametrize("files_expected", ["5", -1, True, 1.5, [], {}])
def test_bad_files_expected_drops_the_whole_entry(files_expected):
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {
            "naming_quality": _coverage_entry(files_expected=files_expected),
        },
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {}
    assert "dimension_coverage.naming_quality" in report.replaced


@pytest.mark.parametrize("files_expected", [None, 0, 7])
def test_usable_files_expected_values_survive(files_expected):
    entry = _coverage_entry(files_expected=files_expected)
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {"naming_quality": entry},
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {"naming_quality": entry}
    assert "dimension_coverage.naming_quality" not in report.replaced


@pytest.mark.parametrize(
    "expected_evidence_files",
    [None, "src/a.py", 5, ["src/a.py", 5], {"a.py": True}],
)
def test_bad_expected_evidence_files_drops_the_whole_entry(expected_evidence_files):
    entry = _coverage_entry(expected_evidence_files=expected_evidence_files)
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {"naming_quality": entry},
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {}
    assert "dimension_coverage.naming_quality" in report.replaced


def test_entry_without_expected_evidence_key_survives_repair():
    """Entries persisted before the expected list existed stay loadable."""
    entry = _coverage_entry()
    entry.pop("expected_evidence_files")
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "dimension_coverage": {"naming_quality": entry},
    }

    report = normalize_and_repair(state)

    assert state["dimension_coverage"] == {"naming_quality": entry}
    assert "dimension_coverage.naming_quality" not in report.replaced

def test_non_object_runner_usage_entry_is_dropped_and_reported():
    state = {
        "version": CURRENT_VERSION,
        "work_items": {},
        "runner_usage": {
            "kept": {"model": "m"},
            "dropped": ["not", "an", "object"],
        },
    }

    report = normalize_and_repair(state)

    assert state["runner_usage"] == {"kept": {"model": "m"}}
    assert (
        report.replaced["runner_usage.dropped"] == "list with 3 entries discarded"
    )


def test_load_state_repairs_corrupt_coverage_and_warns(tmp_path, capsys):
    state_file = tmp_path / "state.json"
    state_file.write_text(
        json.dumps(
            {
                "version": CURRENT_VERSION,
                "work_items": {},
                "dimension_coverage": {"naming_quality": {"files_read": "nope"}},
            }
        )
    )

    loaded = load_state(state_file)

    assert loaded["dimension_coverage"] == {}
    stderr = capsys.readouterr().err
    assert "1 replaced" in stderr
    assert "dimension_coverage.naming_quality" not in stderr
    assert list(tmp_path.glob("state.json.corrupted*"))
