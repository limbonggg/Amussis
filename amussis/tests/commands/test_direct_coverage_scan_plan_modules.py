"""Behavioural tests for the plan/review/scan/go split modules.

Replaces the ``assert callable(module.attr)`` inventory that could not fail:
every test below drives the real function and asserts an observable effect.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from amussis.engine.plan_state import cluster_issue_ids
from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.app.commands.resolve.apply import _resolve_all_patterns
from amussis.app.commands.resolve.selection import _validate_resolve_inputs
from amussis.app.commands.scan.reporting.text import build_workflow_guide
from amussis.app.commands.scan.wontfix import augment_with_stale_wontfix_issues
from amussis.base.exception_sets import EXIT_USAGE, CommandError
from amussis.engine.planning.scorecard_policy import _compose_scorecard_dimensions
from amussis.languages._framework.scaffold_move import find_replacements
from amussis.languages.go.commands import get_detect_commands

# ---------------------------------------------------------------------------
# cluster membership / pattern resolution
# ---------------------------------------------------------------------------

def test_cluster_issue_ids_strips_blank_and_duplicate_members() -> None:
    assert cluster_issue_ids({"issue_ids": [" a ", "a", "", "b", 3]}) == ["a", "b"]


def test_cluster_issue_ids_of_an_empty_cluster_is_empty() -> None:
    assert cluster_issue_ids({}) == []


def test_resolve_ids_from_patterns_matches_only_the_globbed_ids() -> None:
    state = {
        "work_items": {
            "unused::a.py::foo": {"id": "unused::a.py::foo", "status": "open"},
            "unused::b.py::bar": {"id": "unused::b.py::bar", "status": "open"},
        }
    }

    assert resolve_ids_from_patterns(state, ["unused::a.py::*"]) == ["unused::a.py::foo"]


def test_resolve_all_patterns_resolves_matching_items_and_leaves_the_rest_open() -> None:
    state = {
        "work_items": {
            "unused::a.py::foo": {"id": "unused::a.py::foo", "status": "open", "detector": "unused"},
            "unused::b.py::bar": {"id": "unused::b.py::bar", "status": "open", "detector": "unused"},
        }
    }
    args = argparse.Namespace(patterns=["unused::a.py::*"], status="fixed", note="done")

    resolved = _resolve_all_patterns(state, args, attestation="attested")

    assert resolved == ["unused::a.py::foo"]
    assert state["work_items"]["unused::a.py::foo"]["status"] == "fixed"
    assert state["work_items"]["unused::a.py::foo"]["note"] == "done"
    assert state["work_items"]["unused::b.py::bar"]["status"] == "open"


# ---------------------------------------------------------------------------
# resolve input validation
# ---------------------------------------------------------------------------

def test_validate_resolve_inputs_rejects_a_missing_attestation() -> None:
    """A rejected attestation is a usage error: the caller can supply one.

    This is the reachable half of ``_validate_resolve_inputs`` -- every
    production call passes ``status="fixed"`` -- and it used to exit 1, which a
    script cannot distinguish from "the command ran and the fix failed".
    """
    args = argparse.Namespace(status=None, note=None, attest=None)

    with pytest.raises(CommandError, match="valid attestation") as exc_info:
        _validate_resolve_inputs(args, None)

    assert exc_info.value.exit_code == EXIT_USAGE



# ---------------------------------------------------------------------------
# scorecard composition
# ---------------------------------------------------------------------------

def test_compose_scorecard_dimensions_keeps_the_objective_prefix_first() -> None:
    composed = _compose_scorecard_dimensions(("naming_quality",))

    assert composed[:5] == (
        "File health",
        "Code quality",
        "Duplication",
        "Test health",
        "Security",
    )
    assert composed[-1] == "naming_quality"


def test_compose_scorecard_dimensions_with_no_subjective_order_is_the_prefix() -> None:
    assert _compose_scorecard_dimensions(()) == (
        "File health",
        "Code quality",
        "Duplication",
        "Test health",
        "Security",
    )


# ---------------------------------------------------------------------------
# workflow guide
# ---------------------------------------------------------------------------

def test_build_workflow_guide_embeds_the_caller_attestation_example() -> None:
    guide = build_workflow_guide(attest_example="MY-ATTEST-EXAMPLE")

    assert "MY-ATTEST-EXAMPLE" in guide
    assert "amussis next" in guide


# ---------------------------------------------------------------------------
# stale wontfix augmentation
# ---------------------------------------------------------------------------

def test_augment_with_stale_wontfix_issues_ignores_an_empty_state(tmp_path: Path) -> None:
    issues = [{"id": "a", "status": "open"}]

    augmented, monitored = augment_with_stale_wontfix_issues(
        issues,
        state={"scan_count": 10, "work_items": {}},
        scan_path=tmp_path,
        project_root=tmp_path,
        decay_scans=3,
    )

    assert augmented == issues
    assert monitored == 0


def test_augment_with_stale_wontfix_issues_ignores_items_outside_the_scan_scope(
    tmp_path: Path,
) -> None:
    """A wontfix item for another tree must not be re-triaged by this scan."""
    issues = [{"id": "a", "status": "open", "file": "elsewhere/b.py"}]
    state = {
        "scan_count": 10,
        "work_items": {
            "a": {"id": "a", "status": "wontfix", "file": "elsewhere/b.py"},
        },
    }

    _, monitored = augment_with_stale_wontfix_issues(
        issues,
        state=state,
        scan_path=tmp_path / "in_scope",
        project_root=tmp_path,
        decay_scans=3,
    )

    assert monitored == 0


# ---------------------------------------------------------------------------
# language surface
# ---------------------------------------------------------------------------

def test_go_detect_commands_expose_the_expected_registry() -> None:
    assert sorted(get_detect_commands()) == [
        "complexity",
        "cycles",
        "deps",
        "dupes",
        "large",
        "orphaned",
    ]


def test_scaffold_find_replacements_is_empty_for_an_absent_symbol() -> None:
    assert find_replacements("a", "b", {}) == {}
