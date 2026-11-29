"""Triage stage commands refuse to write when protection is unreadable.

``confirm observe`` auto-skips false-positive items, the observe stage rewrites
``issue_dispositions`` and undoes auto-skips, and the reflect stage persists a
disposition per ledger entry. Every one of those writes is filtered by the
persisted protection record; the lenient accessor returns an *empty* set when
that record is corrupt, so the filter silently stops excluding the very items
protection exists to pin.

These tests pin the command-boundary behaviour: refuse with
``PlanGateBlockedError`` before any mutation, and leave the plan untouched.
The meta-shape case is what the old code got wrong (it read a meta-only
accessor). The top-level-marker case is the one that accessor could not see at
all.
"""

from __future__ import annotations

import argparse
import contextlib
import copy
from types import SimpleNamespace

import pytest

from amussis.app.commands.plan.triage.confirmations.basic import (
    _apply_observe_auto_skips,
    _undo_observe_auto_skips,
)
from amussis.app.commands.plan.triage.confirmations.router import cmd_confirm_stage
from amussis.app.commands.plan.triage.services import TriageServices
from amussis.app.commands.plan.triage.stages import observe as observe_mod
from amussis.app.commands.plan.triage.stages import reflect as reflect_mod
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_state import empty_plan

_ATTESTATION = (
    "I have thoroughly reviewed the observe summary against the code evidence "
    "and the verdicts reflect what the files actually contain."
)

_PROTECTED_ID = "review::a"
_OBSERVE_ISSUE_ID = "review::design::aabbccdd"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _recorded_observe_stage(*, issue_count: int = 0) -> dict:
    return {
        "stage": "observe",
        "report": "Observed the queue and recorded verdicts for the cited issues.",
        "cited_ids": [],
        "timestamp": "2026-03-01T00:00:00Z",
        "issue_count": issue_count,
    }


def _plan_with_observe() -> dict:
    plan = empty_plan()
    plan["queue_order"] = [_PROTECTED_ID]
    meta = plan["epic_triage_meta"]
    meta["issue_dispositions"] = {
        _PROTECTED_ID: {"verdict": "false positive", "verdict_reasoning": "not real"}
    }
    meta["triage_stages"] = {"observe": _recorded_observe_stage()}
    return plan


def _corrupt_meta(plan: dict) -> dict:
    """Protection persisted as a non-list: unreadable, but visible to meta reads."""
    plan["epic_triage_meta"]["protected_review_issue_ids"] = 5
    return plan


def _corrupt_marker(plan: dict) -> dict:
    """Corruption visible only at the top level, with a valid-looking meta.

    ``protected_review_issue_ids_from_meta(meta)`` cannot see this marker, so
    the old code treated the record as an intact empty set.
    """
    plan["epic_triage_meta_corrupt"] = "str"
    return plan


def _fake_services(plan: dict, saved: list[dict], *, review_issues: dict | None = None):
    return TriageServices(
        command_runtime=lambda _args: SimpleNamespace(
            state={"issues": {}, "scan_count": 0, "dimension_scores": {}}
        ),
        load_plan=lambda: plan,
        save_plan=lambda current: saved.append(current),
        collect_triage_input=lambda _plan, _state: SimpleNamespace(
            review_issues=review_issues or {},
            open_issues=review_issues or {},
            resolved_issues={},
            new_since_last=[],
            resolved_since_last=[],
            existing_clusters={},
        ),
        detect_recurring_patterns=lambda _open, _resolved: {},
        append_log_entry=lambda *_a, **_k: None,
        extract_issue_citations=lambda _text, _ids: set(),
        build_triage_prompt=lambda _si: "prompt",
        plan_lock=lambda: contextlib.nullcontext(),
    )


def _confirm_observe(plan: dict, saved: list[dict]) -> None:
    cmd_confirm_stage(
        argparse.Namespace(confirm="observe", attestation=_ATTESTATION),
        services=_fake_services(plan, saved),
    )


# ---------------------------------------------------------------------------
# AC2 — confirm observe refuses on a corrupt record
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "corrupt",
    [_corrupt_meta, _corrupt_marker],
    ids=["wrong-shape-meta", "top-level-marker"],
)
def test_confirm_observe_refuses_on_corrupt_protection_record(corrupt) -> None:
    plan = corrupt(_plan_with_observe())
    skipped_before = copy.deepcopy(plan["skipped"])
    saved: list[dict] = []

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _confirm_observe(plan, saved)

    message = str(excinfo.value)
    # One shared recovery instruction, and it names the exact repair step.
    assert "protected_review_issue_ids" in message
    assert "plan.json" in message
    # Nothing was written and nothing was persisted.
    assert plan["skipped"] == skipped_before
    assert saved == []


def test_confirm_observe_names_the_actual_corruption_detail() -> None:
    plan = _corrupt_marker(_plan_with_observe())

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _confirm_observe(plan, [])

    assert "epic_triage_meta was persisted as str" in str(excinfo.value)


def test_confirm_observe_still_auto_skips_on_a_readable_record() -> None:
    plan = _plan_with_observe()
    plan["epic_triage_meta"]["protected_review_issue_ids"] = []
    saved: list[dict] = []

    _confirm_observe(plan, saved)

    assert plan["skipped"][_PROTECTED_ID]["kind"] == "triage_observe_auto"
    assert _PROTECTED_ID not in plan["queue_order"]
    assert saved


def test_confirm_observe_leaves_a_readable_protected_item_alone() -> None:
    plan = _plan_with_observe()
    plan["epic_triage_meta"]["protected_review_issue_ids"] = [_PROTECTED_ID]
    saved: list[dict] = []

    _confirm_observe(plan, saved)

    # Readable behaviour is unchanged: no auto-skip entry, and the protection
    # sanitation drops the item from automation-owned containers.
    assert _PROTECTED_ID not in plan["skipped"]
    assert _PROTECTED_ID not in plan["epic_triage_meta"]["issue_dispositions"]
    assert _PROTECTED_ID not in plan["queue_order"]


# ---------------------------------------------------------------------------
# The auto-skip helpers are themselves write paths: they refuse too
# ---------------------------------------------------------------------------


def test_apply_auto_skips_refuses_on_corrupt_record() -> None:
    plan = _corrupt_meta(_plan_with_observe())
    saved: list[dict] = []

    with pytest.raises(PlanGateBlockedError):
        _apply_observe_auto_skips(
            plan, plan["epic_triage_meta"], _fake_services(plan, saved)
        )

    assert plan["skipped"] == {}
    assert saved == []


def test_undo_auto_skips_refuses_on_corrupt_record() -> None:
    plan = _corrupt_marker(_plan_with_observe())
    plan["skipped"][_PROTECTED_ID] = {
        "issue_id": _PROTECTED_ID,
        "kind": "triage_observe_auto",
    }
    plan["epic_triage_meta"]["issue_dispositions"][_PROTECTED_ID]["decision_source"] = (
        "observe_auto"
    )

    with pytest.raises(PlanGateBlockedError):
        _undo_observe_auto_skips(plan, plan["epic_triage_meta"])

    assert _PROTECTED_ID in plan["skipped"]


# ---------------------------------------------------------------------------
# AC2 (same class) — observe stage refuses before undoing auto-skips
# ---------------------------------------------------------------------------

_OBSERVE_REPORT = (
    "- hash: aabbccdd\n"
    "  verdict: false-positive\n"
    "  verdict_reasoning: The helper is exercised by the parser test.\n"
    "  files_read: [src/example.py]\n"
    "  recommendation: No action needed\n"
)


def _observe_plan() -> dict:
    plan = empty_plan()
    plan["queue_order"] = ["triage::observe", _OBSERVE_ISSUE_ID]
    plan["skipped"][_OBSERVE_ISSUE_ID] = {
        "issue_id": _OBSERVE_ISSUE_ID,
        "kind": "triage_observe_auto",
        "reason": "false positive",
    }
    meta = plan["epic_triage_meta"]
    meta["issue_dispositions"] = {
        _OBSERVE_ISSUE_ID: {
            "verdict": "false positive",
            "decision": "skip",
            "target": "false positive",
            "decision_source": "observe_auto",
        }
    }
    meta["triage_stages"] = {
        "strategize": {
            "stage": "strategize",
            "report": "{}",
            "confirmed_at": "2026-03-01T00:00:00Z",
            "confirmed_text": "auto-confirmed",
        }
    }
    return plan


def _run_observe(plan: dict, saved: list[dict]) -> None:
    observe_mod._cmd_stage_observe(
        argparse.Namespace(report=_OBSERVE_REPORT, attestation=None),
        services=_fake_services(
            plan,
            saved,
            review_issues={
                _OBSERVE_ISSUE_ID: {
                    "status": "open",
                    "detector": "review",
                    "detail": {"dimension": "design"},
                }
            },
        ),
        has_triage_in_queue_fn=lambda _plan: True,
        inject_triage_stages_fn=lambda _plan: None,
    )


@pytest.mark.parametrize(
    "corrupt",
    [_corrupt_meta, _corrupt_marker],
    ids=["wrong-shape-meta", "top-level-marker"],
)
def test_observe_stage_refuses_and_keeps_existing_auto_skip(corrupt) -> None:
    plan = corrupt(_observe_plan())
    skipped_before = copy.deepcopy(plan["skipped"])
    saved: list[dict] = []

    with pytest.raises(PlanGateBlockedError):
        _run_observe(plan, saved)

    # The protected auto-skip was not undone and the stage did not persist.
    assert plan["skipped"] == skipped_before
    assert saved == []


def test_observe_stage_still_undoes_auto_skips_on_a_readable_record() -> None:
    plan = _observe_plan()
    plan["epic_triage_meta"]["protected_review_issue_ids"] = []
    saved: list[dict] = []

    _run_observe(plan, saved)

    # A fresh observe run replaces the disposition map, so the auto-skip is undone.
    assert _OBSERVE_ISSUE_ID not in plan["skipped"]
    assert saved


# ---------------------------------------------------------------------------
# AC2 (same class) — reflect stage refuses before persisting dispositions
# ---------------------------------------------------------------------------


def _reflect_plan() -> dict:
    plan = empty_plan()
    plan["queue_order"] = ["triage::reflect", _PROTECTED_ID]
    plan["epic_triage_meta"]["triage_stages"] = {
        "observe": {
            "stage": "observe",
            "report": "x" * 120,
            "confirmed_at": "2026-03-01T00:00:00Z",
        }
    }
    return plan


def _run_reflect(plan: dict, saved: list[dict]) -> bool:
    return reflect_mod._cmd_stage_reflect(
        argparse.Namespace(
            report='## Coverage Ledger\n- a -> skip "held"\n## Strategy\n' + "x" * 80,
            attestation=None,
        ),
        services=_fake_services(
            plan, saved, review_issues={_PROTECTED_ID: {"status": "open"}}
        ),
    )


@pytest.mark.parametrize(
    "corrupt",
    [_corrupt_meta, _corrupt_marker],
    ids=["wrong-shape-meta", "top-level-marker"],
)
def test_reflect_stage_refuses_before_persisting_dispositions(corrupt) -> None:
    plan = corrupt(_reflect_plan())
    saved: list[dict] = []

    with pytest.raises(PlanGateBlockedError):
        _run_reflect(plan, saved)

    assert "issue_dispositions" not in plan["epic_triage_meta"]
    assert "reflect" not in plan["epic_triage_meta"]["triage_stages"]
    assert saved == []
