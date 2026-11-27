"""Malformed ``zone_overrides`` values must never abort zone classification.

``FileZoneMap`` is built during scan, review, and ``zone show`` from the
operator config, which is hand-editable JSON: any value JSON allows can appear
where a zone name belongs. A non-mapping root used to raise ``AttributeError``
from ``.get`` and abort the whole build; object/list values were rejected only
because ``Enum``'s own lookup happens to raise ``ValueError`` for them -- an
interpreter implementation detail, not a contract this module holds. Only a
real zone name may win an override; everything else falls back to the path
rules, the same fallback an unknown zone name already took.
"""

from __future__ import annotations

import logging

import pytest

from amussis.engine.contracts.zones import (
    FileZoneMap,
    Zone,
    ZoneRule,
    classify_file,
)

_LOGGER = "amussis.engine.contracts.zones"

_RULES = [
    ZoneRule(Zone.TEST, ["/tests/"]),
    ZoneRule(Zone.SCRIPT, ["/scripts/"]),
]


def _debug_records(caplog) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.name == _LOGGER]


def test_valid_override_wins_over_a_matching_rule() -> None:
    zone_map = FileZoneMap(
        ["tests/test_unit.py"], _RULES, overrides={"tests/test_unit.py": "vendor"}
    )
    assert zone_map.get("tests/test_unit.py") is Zone.VENDOR


@pytest.mark.parametrize(
    "malformed_value",
    [
        pytest.param({"nested": "test"}, id="object"),
        pytest.param(["test"], id="list"),
        pytest.param(5, id="number"),
        pytest.param(True, id="boolean"),
    ],
)
def test_malformed_override_value_is_ignored(malformed_value) -> None:
    overrides = {"tests/test_unit.py": malformed_value}
    zone_map = FileZoneMap(["tests/test_unit.py"], _RULES, overrides=overrides)
    assert zone_map.get("tests/test_unit.py") is Zone.TEST


def test_invalid_zone_name_keeps_falling_through() -> None:
    overrides = {"scripts/run.py": "not_a_zone"}
    zone_map = FileZoneMap(["scripts/run.py"], _RULES, overrides=overrides)
    assert zone_map.get("scripts/run.py") is Zone.SCRIPT


def test_malformed_entries_do_not_mask_valid_overrides() -> None:
    overrides = {
        "src/keep.py": "vendor",
        "src/bad.py": {"zone": "test"},
        "tests/test_unit.py": ["config"],
        "scripts/run.py": None,
    }
    zone_map = FileZoneMap(list(overrides), _RULES, overrides=overrides)

    assert zone_map.get("src/keep.py") is Zone.VENDOR
    assert zone_map.get("src/bad.py") is Zone.PRODUCTION
    assert zone_map.get("tests/test_unit.py") is Zone.TEST
    assert zone_map.get("scripts/run.py") is Zone.SCRIPT


@pytest.mark.parametrize(
    "malformed_root",
    [
        pytest.param(["test"], id="list"),
        pytest.param("test", id="string"),
        pytest.param(7, id="number"),
    ],
)
def test_malformed_override_root_is_ignored(malformed_root) -> None:
    zone_map = FileZoneMap(["tests/test_unit.py"], _RULES, overrides=malformed_root)
    assert zone_map.get("tests/test_unit.py") is Zone.TEST
    assert classify_file("tests/test_unit.py", _RULES, malformed_root) is Zone.TEST


def test_rel_fn_classification_ignores_malformed_overrides() -> None:
    """Scan/review/show key overrides project-relative, not by absolute path."""

    def rel_fn(path: str) -> str:
        return path.removeprefix("/project/")

    overrides = {
        "src/keep.py": "vendor",
        "tests/test_unit.py": ["vendor"],
    }
    files = ["/project/src/keep.py", "/project/tests/test_unit.py"]
    zone_map = FileZoneMap(files, _RULES, rel_fn=rel_fn, overrides=overrides)

    assert zone_map.get("/project/src/keep.py") is Zone.VENDOR
    assert zone_map.get("/project/tests/test_unit.py") is Zone.TEST


def test_raw_v2_envelope_cannot_authorize_a_nested_zone() -> None:
    """A v2 envelope that leaks past the read seam stays inert here.

    ``FileZoneMap`` consumes the flat ``{rel_path: zone}`` projection only. It
    must never descend into ``projects``/``global`` buckets, or an unexpected
    nested shape would become a zone decision instead of a rejected value.
    """
    envelope = {
        "version": 2,
        "projects": {"/root/project": {"tests/test_unit.py": "vendor"}},
        "global": {"tests/test_unit.py": "vendor"},
    }
    zone_map = FileZoneMap(["tests/test_unit.py"], _RULES, overrides=envelope)
    assert zone_map.get("tests/test_unit.py") is Zone.TEST


@pytest.mark.parametrize(
    "malformed_value",
    [
        pytest.param({"nested": "test"}, id="object"),
        pytest.param(["test"], id="list"),
        pytest.param(5, id="number"),
        pytest.param(True, id="boolean"),
        pytest.param(None, id="null"),
    ],
)
def test_classify_file_ignores_malformed_override_values(
    malformed_value,
) -> None:
    overrides = {"tests/test_unit.py": malformed_value}
    assert classify_file("tests/test_unit.py", _RULES, overrides) is Zone.TEST


def test_malformed_value_is_reported_once_per_entry(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    overrides = {
        "src/object.py": {"zone": "test"},
        "src/list.py": ["test"],
    }
    files = [f"src/file_{index}.py" for index in range(30)]
    FileZoneMap([*files, *overrides], _RULES, overrides=overrides)

    records = _debug_records(caplog)
    assert len(records) == 2
    messages = " ".join(record.getMessage() for record in records)
    assert "src/object.py" in messages
    assert "src/list.py" in messages


def test_malformed_root_is_reported_once_for_the_whole_map(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    files = [f"src/file_{index}.py" for index in range(30)]
    zone_map = FileZoneMap(files, _RULES, overrides=["test"])

    assert {zone_map.get(path) for path in files} == {Zone.PRODUCTION}
    records = _debug_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG


def test_null_override_stays_quiet(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    FileZoneMap(["scripts/run.py"], _RULES, overrides={"scripts/run.py": None})
    assert _debug_records(caplog) == []


def test_invalid_zone_name_is_reported_once_at_debug(caplog) -> None:
    caplog.set_level(logging.DEBUG, logger=_LOGGER)
    files = ["scripts/run.py", "src/other.py", "tests/test_unit.py"]
    FileZoneMap(files, _RULES, overrides={"scripts/run.py": "not_a_zone"})

    records = _debug_records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.DEBUG
    assert "scripts/run.py" in records[0].getMessage()
