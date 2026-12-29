"""Shared fixtures for plan meta-container repair tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from amussis.engine.plan_state import load_plan

# ``active_triage_issue_ids`` is deliberately exempt from container repair:
# corruption must survive load so the frozen-scope validator fails closed.
META_ID_LIST_KEYS = (
    "triaged_ids",
    "synthesized_ids",
    "dismissed_ids",
    "undispositioned_issue_ids",
)
LEGACY_META_ID_LIST_KEYS = META_ID_LIST_KEYS[1:]

CORRUPT_CONTAINERS = (
    pytest.param(None, id="null"),
    pytest.param(42, id="number"),
    pytest.param("review::a.py::x", id="string"),
    pytest.param({"review::a.py::x": True}, id="object"),
)


def write_plan(path: Path, payload: dict) -> None:
    """Write a plan JSON fixture to *path*."""
    path.write_text(json.dumps(payload))


def assert_valid_plan_loads_without_repair(
    tmp_path: Path,
    capsys,
    payload: dict,
    expected_ids: list[str],
    *,
    key: str = "triaged_ids",
) -> dict:
    """Load *payload*, then assert it is neither rewritten nor reported."""
    path = tmp_path / "plan.json"
    write_plan(path, payload)
    plan = load_plan(path)
    assert plan["epic_triage_meta"][key] == expected_ids
    assert "repaired" not in capsys.readouterr().err.lower()
    assert not list(tmp_path.glob("plan.json.corrupted*"))
    return plan
