"""Corrupt persisted ``detector``/``file``/``note`` scalars never brick a scan.

A persisted work item is input: one explicit non-string value used to survive
load repair and crash the next merge (``Path(None)``, unhashable detector,
``5 in note``). These tests pin the normalization contract (coerce + report),
the validator's matching checks, and the merge/upsert defenses for values that
still reach the merge layer from an in-memory or legacy document.
"""

import pytest

from amussis.base.repair import RepairReport
from amussis.engine._state.merge_issues import (
    find_suspect_detectors,
    upsert_issues,
    verify_disappeared,
)
from amussis.engine._state.schema import (
    ensure_state_defaults,
    validate_work_item,
)
from amussis.state import MergeScanOptions, empty_state, merge_scan

NOW = "2026-01-01T00:00:00+00:00"


def _raw_item(item_id="i1", **overrides):
    base = {
        "id": item_id,
        "detector": "det",
        "file": "a.py",
        "tier": 3,
        "confidence": "medium",
        "summary": "s",
        "detail": {},
        "status": "open",
        "note": None,
        "first_seen": NOW,
        "last_seen": NOW,
        "resolved_at": None,
        "reopen_count": 0,
    }
    base.update(overrides)
    return base


def _fixed_fields(report):
    return {field for _, field in report.fields_fixed}


def _normalized_item(**overrides):
    """Build one item through the real defaulting stage as a valid baseline."""
    state = empty_state()
    state["work_items"] = {"i1": _raw_item(**overrides)}
    ensure_state_defaults(state)
    return state["work_items"]["i1"]


@pytest.mark.parametrize(
    ("field", "raw", "expected"),
    [
        ("detector", None, "unknown"),
        ("detector", {}, "unknown"),
        ("detector", "", "unknown"),
        ("file", None, ""),
        ("file", 5, ""),
        ("file", [], ""),
        ("note", 5, None),
        ("note", [1, 2], None),
    ],
)
def test_corrupt_scalar_is_coerced_and_reported(field, raw, expected):
    state = empty_state()
    state["work_items"] = {"i1": _raw_item(**{field: raw})}
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    item = state["work_items"]["i1"]
    assert item[field] == expected
    assert field in _fixed_fields(report)


def test_valid_scalars_are_untouched_and_unreported():
    state = empty_state()
    state["work_items"] = {"i1": _raw_item()}
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    item = state["work_items"]["i1"]
    assert (item["detector"], item["file"], item["note"]) == ("det", "a.py", None)
    assert not ({"detector", "file", "note"} & _fixed_fields(report))
    assert validate_work_item("i1", item) == []


def test_validate_work_item_flags_corrupt_scalar_types():
    item = _normalized_item()
    item["detector"] = {}
    item["file"] = []
    item["note"] = [1, 2]

    problems = validate_work_item("i1", item)

    assert {"invalid detector", "invalid file", "invalid note"} <= set(problems)


@pytest.mark.parametrize("bad_file", [None, 5, [], {}])
def test_verify_disappeared_survives_nonstring_file(bad_file):
    existing = {"i1": _raw_item(file=bad_file)}

    result = verify_disappeared(
        existing,
        set(),
        set(),
        NOW,
        lang=None,
        scan_path="src",
        exclude=("vendor",),
        attested_excludes=("vendor",),
        project_root=None,
        zone_map=None,
        confirmed_detectors=set(),
    )

    assert result[0] == 0


@pytest.mark.parametrize("bad_detector", [{}, ["det"]])
def test_verify_disappeared_survives_nonstring_detector(bad_detector):
    existing = {"i1": _raw_item(detector=bad_detector)}

    result = verify_disappeared(
        existing,
        set(),
        {"smells"},
        NOW,
        lang=None,
        scan_path=None,
        project_root=None,
        zone_map=None,
        confirmed_detectors=set(),
    )

    assert result[0] == 0


def test_auto_resolved_nonstring_note_does_not_crash_backfill():
    existing = {"i1": _raw_item(status="auto_resolved", note=5)}

    verify_disappeared(existing, set(), set(), NOW, lang=None, scan_path=None)

    assert existing["i1"].get("resolution_kind") is None


@pytest.mark.parametrize("bad_detector", [None, {}])
def test_find_suspect_detectors_returns_strings_only(bad_detector):
    existing = {
        "i1": _raw_item("i1", detector=bad_detector),
        "i2": _raw_item("i2", detector="smells"),
    }

    suspect = find_suspect_detectors(existing, {}, False, ran_detectors={"other"})

    assert suspect
    assert all(isinstance(detector, str) for detector in suspect)


def test_merge_scan_diff_suspect_detectors_are_strings():
    state = empty_state()
    state["work_items"] = {"i1": _raw_item(detector=None)}

    diff = merge_scan(state, [], MergeScanOptions(potentials={"other": 1}))

    assert all(isinstance(detector, str) for detector in diff["suspect_detectors"])


def test_merge_scan_survives_corrupt_file_with_exclusion():
    state = empty_state()
    state["work_items"] = {"i1": _raw_item(file=5)}

    diff = merge_scan(
        state,
        [],
        MergeScanOptions(exclude=("vendor",), potentials={"det": 1}),
    )

    assert state["work_items"]["i1"]["file"] == ""
    assert all(isinstance(detector, str) for detector in diff["suspect_detectors"])


def test_upsert_coerces_corrupt_scalars_before_persisting():
    existing: dict = {}
    current = [_raw_item(detector={}, file=[], note=[1, 2])]

    upsert_issues(existing, current, [], NOW, lang=None)

    stored = existing["i1"]
    assert stored["detector"] == "unknown"
    assert stored["file"] == ""
    assert stored["note"] is None


def test_upsert_refreshes_scoring_exclusion_metadata():
    """A later measured scan must not inherit scan-only exclusion metadata."""
    existing: dict = {}

    upsert_issues(
        existing,
        [_raw_item(scoring_excluded=True)],
        [],
        NOW,
        lang=None,
    )
    assert existing["i1"]["scoring_excluded"] is True

    upsert_issues(existing, [_raw_item()], [], NOW, lang=None)

    assert "scoring_excluded" not in existing["i1"]
