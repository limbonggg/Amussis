"""Shared helpers for plan triage command tests."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

import amussis.app.commands.plan.triage.cmd as triage_mod
from amussis.app.commands.plan.triage.services import TriageServices
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import TRIAGE_STAGE_IDS
from amussis.engine.plan_triage import TriageInput
from amussis.tests.plan._epic_triage_fixtures import review_issues

_CONFIRMED_TEXT = "I have thoroughly reviewed all the issues in this stage"
_NAMING_CONFIRMED_TEXT = (
    "I have thoroughly reviewed all the issues in naming dimension "
    "and this stage analysis is complete"
)
FIVE_ISSUE_VERDICT_REPORT = (
    "- hash: r1\n"
    "  verdict: genuine\n"
    "  verdict_reasoning: test.py line 3 uses an inconsistent naming convention.\n"
    "  files_read: [test.py]\n"
    "  recommendation: Rename to match the module convention\n"
    "\n"
    "- hash: r2\n"
    "  verdict: genuine\n"
    "  verdict_reasoning: test.py line 11 duplicates the helper below.\n"
    "  files_read: [test.py]\n"
    "  recommendation: Extract a shared helper\n"
    "\n"
    "- hash: r3\n"
    "  verdict: false-positive\n"
    "  verdict_reasoning: test.py line 19 already uses the constant.\n"
    "  files_read: [test.py]\n"
    "  recommendation: No action needed\n"
    "\n"
    "- hash: r4\n"
    "  verdict: genuine\n"
    "  verdict_reasoning: test.py line 27 hard-codes a value twice.\n"
    "  files_read: [test.py]\n"
    "  recommendation: Hoist the value to a constant\n"
    "\n"
    "- hash: r5\n"
    "  verdict: false-positive\n"
    "  verdict_reasoning: test.py line 35 is covered by the integration test.\n"
    "  files_read: [test.py]\n"
    "  recommendation: No action needed\n"
)
TWO_ISSUE_VERDICT_REPORT = (
    "- hash: r1\n"
    "  verdict: genuine\n"
    "  verdict_reasoning: test.py line 3 has the naming inconsistency.\n"
    "  files_read: [test.py]\n"
    "  recommendation: Apply the rename\n"
    "\n"
    "- hash: r2\n"
    "  verdict: genuine\n"
    "  verdict_reasoning: test.py line 11 duplicates the helper.\n"
    "  files_read: [test.py]\n"
    "  recommendation: Extract the helper\n"
)
_LONG_STAGE_REPORT = (
    "A sufficiently long report for the stage that meets minimum "
    "length requirements and more text to ensure validation passes"
    " — covers r1 r2 r3 r4 r5"
)
COMPLETE_STRATEGY = (
    "Execute fix-naming cluster first to resolve all naming convention "
    "issues across the codebase. Start with the most impactful files "
    "and work outward. Verify each fix with a scan afterwards. "
    "The approach addresses root causes rather than symptoms. "
    "After naming is clean, reassess remaining issues."
)

_BASE_ARGS: dict[str, Any] = {
    "lang": None,
    "path": ".",
    "confirm": None,
    "attestation": None,
    "confirmed": None,
    "stage": None,
    "report": None,
    "complete": False,
    "confirm_existing": False,
    "strategy": None,
    "note": None,
    "start": False,
    "dry_run": False,
}

_RUNNER_ARGS: dict[str, Any] = {
    **_BASE_ARGS,
    "run_stages": False,
    "runner": "codex",
    "report_file": None,
    "only_stages": None,
    "stage_prompt": None,
    "stage_prompt_preview": None,
}


def state_with_issues(
    *ids: str,
    dimension: str = "naming",
    last_scan: str | None = None,
) -> dict[str, Any]:
    """Build minimal state with open review issues in a given dimension."""
    issues: dict[str, Any] = review_issues(*ids, dimension=dimension)
    state: dict[str, Any] = {
        "issues": issues,
        "work_items": issues,
        "scan_count": 5,
    }
    if last_scan is not None:
        state["last_scan"] = last_scan
    state["dimension_scores"] = {}
    return state


def state_with_review_issues(
    *ids: str, last_scan: str | None = None
) -> dict[str, Any]:
    """Build minimal state with open abstraction-fitness review issues."""
    return state_with_issues(
        *ids, dimension="abstraction_fitness", last_scan=last_scan
    )


def completion_state_with_review_issues(*ids: str) -> dict[str, Any]:
    """Build the completion-cleanup state shape with a recorded last scan."""
    return state_with_review_issues(
        *ids, last_scan="2026-01-01T00:00:00+00:00"
    )


def fake_runtime(state: dict) -> Any:
    return type("Ctx", (), {"state": state, "config": {}})()


def fake_args(**overrides: Any) -> argparse.Namespace:
    """Build an argparse.Namespace with default triage args."""
    return argparse.Namespace(**{**_BASE_ARGS, **overrides})


def runner_fake_args(**overrides: Any) -> argparse.Namespace:
    """Build triage args including runner/report options."""
    return argparse.Namespace(**{**_RUNNER_ARGS, **overrides})


def fake_services(
    plan: Any,
    state: dict,
    save_plan_fn: Callable[..., Any] | None = None,
    *,
    append_log_entry: Callable[..., Any] | None = None,
    plan_lock: Callable[..., Any] | None = None,
) -> TriageServices:
    """Build a fake TriageServices with test stubs."""
    services: dict[str, Any] = {
        "command_runtime": lambda args: fake_runtime(state),
        "load_plan": lambda *a, **kw: plan,
        "save_plan": save_plan_fn or (lambda p, *a, **kw: None),
        "collect_triage_input": lambda p, s: TriageInput(
            review_issues=s.get("issues", {}),
            existing_clusters={},
            dimension_scores={},
            new_since_last=set(),
            resolved_since_last=set(),
            previously_dismissed=[],
            triage_version=1,
            resolved_issues={},
        ),
        "detect_recurring_patterns": lambda _a, _b: {},
        "append_log_entry": append_log_entry or (lambda *a, **kw: None),
        "extract_issue_citations": lambda text, ids: set(),
        "build_triage_prompt": lambda si: "prompt",
        "plan_lock": plan_lock if plan_lock is not None else nullcontext,
    }
    return TriageServices(**services)


def patch_triage(
    monkeypatch: Any,
    plan: Any,
    state: dict,
    save_plan_fn: Callable[..., Any] | None = None,
    *,
    append_log_entry: Callable[..., Any] | None = None,
    plan_lock: Callable[..., Any] | None = None,
) -> None:
    """Apply standard triage monkeypatches."""
    monkeypatch.setattr(
        triage_mod,
        "default_triage_services",
        lambda: fake_services(
            plan,
            state,
            save_plan_fn,
            append_log_entry=append_log_entry,
            plan_lock=plan_lock,
        ),
    )
    monkeypatch.setattr(triage_mod, "require_issue_inventory", lambda s: True)


def _stage_plan() -> dict[str, Any]:
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    return plan


def _stages_for(plan: dict[str, Any]) -> dict[str, Any]:
    meta = plan.setdefault("epic_triage_meta", {})
    return meta.setdefault("triage_stages", {})


def _stage_entry(name: str, report: str) -> dict[str, Any]:
    return {
        "stage": name,
        "report": report,
        "cited_ids": ["r1", "r2", "r3"],
        "timestamp": "2025-06-01T00:00:00Z",
        "issue_count": 5,
    }


def _confirm_stage(entry: dict[str, Any], confirmed_text: str) -> None:
    entry["confirmed_at"] = "2025-06-01T00:01:00Z"
    entry["confirmed_text"] = confirmed_text


def attestation_plan_with_stages(
    *stage_names: str, confirmed: bool = False
) -> dict[str, Any]:
    plan = _stage_plan()
    stages = _stages_for(plan)
    for name in stage_names:
        entry = _stage_entry(
            name,
            f"A sufficiently long report for {name} stage that meets minimum length requirements and more text",
        )
        if name == "observe":
            entry["dimension_names"] = ["naming"]
            entry["dimension_counts"] = {"naming": 5}
        if confirmed:
            _confirm_stage(entry, _CONFIRMED_TEXT)
        stages[name] = entry
    return plan


def recorded_plan_with_stages(
    *stage_names: str, confirmed: bool = False
) -> dict[str, Any]:
    plan = _stage_plan()
    stages = _stages_for(plan)
    names = list(stage_names)
    if names and "strategize" not in names:
        names.insert(0, "strategize")
    for name in names:
        entry = _stage_entry(
            name,
            f"A sufficiently long report for {name} stage that meets minimum length requirements and more text — covers r1 r2 r3",
        )
        if name == "strategize":
            entry["confirmed_text"] = "auto-confirmed"
        if confirmed:
            _confirm_stage(entry, _CONFIRMED_TEXT)
        stages[name] = entry
    return plan


def jump_back_plan_with_stages(
    *stage_names: str, confirmed: bool = False
) -> dict[str, Any]:
    plan = _stage_plan()
    stages = _stages_for(plan)
    names = list(stage_names)
    if names and "strategize" not in names:
        names.insert(0, "strategize")
    for name in names:
        entry = _stage_entry(name, _LONG_STAGE_REPORT)
        if name == "strategize":
            entry["confirmed_text"] = "auto-confirmed"
        if confirmed:
            _confirm_stage(entry, _NAMING_CONFIRMED_TEXT)
        stages[name] = entry
    return plan


def fold_plan_with_stages(
    *stage_names: str, confirmed: bool = False
) -> dict[str, Any]:
    plan = _stage_plan()
    stages = _stages_for(plan)
    for name in stage_names:
        entry = _stage_entry(name, _LONG_STAGE_REPORT)
        if confirmed:
            _confirm_stage(entry, _NAMING_CONFIRMED_TEXT)
        stages[name] = entry
    return plan


def _with_enriched_cluster(plan: dict[str, Any]) -> dict[str, Any]:
    plan["clusters"]["fix-naming"] = {
        "name": "fix-naming",
        "issue_ids": ["r1", "r2", "r3", "r4", "r5"],
        "description": "Fix naming issues",
        "action_steps": ["step 1", "step 2", "step 3", "step 4", "step 5"],
        "auto": False,
        "user_modified": True,
        "created_at": "2025-06-01T00:00:00Z",
        "updated_at": "2025-06-01T00:00:00Z",
        "cluster_key": "",
        "action": None,
    }
    return plan


def enriched_jump_back_plan(
    stage_names: list[str], confirmed: bool = False
) -> dict[str, Any]:
    """Plan with stages + enriched manual clusters."""
    return _with_enriched_cluster(
        jump_back_plan_with_stages(*stage_names, confirmed=confirmed)
    )


def enriched_fold_plan(
    stage_names: list[str], confirmed: bool = False
) -> dict[str, Any]:
    """Plan with stages + enriched manual clusters (for organize tests)."""
    return _with_enriched_cluster(
        fold_plan_with_stages(*stage_names, confirmed=confirmed)
    )


def add_fix_names_cluster(plan: dict[str, Any]) -> dict[str, Any]:
    """Attach a minimal fix-names cluster to *plan*."""
    plan["clusters"]["fix-names"] = {
        "name": "fix-names",
        "description": "Fix naming",
        "issue_ids": ["r1"],
        "action_steps": ["step 1"],
    }
    return plan


__all__ = [
    "COMPLETE_STRATEGY",
    "FIVE_ISSUE_VERDICT_REPORT",
    "TWO_ISSUE_VERDICT_REPORT",
    "add_fix_names_cluster",
    "attestation_plan_with_stages",
    "completion_state_with_review_issues",
    "enriched_fold_plan",
    "enriched_jump_back_plan",
    "fake_args",
    "fake_runtime",
    "fake_services",
    "fold_plan_with_stages",
    "jump_back_plan_with_stages",
    "patch_triage",
    "recorded_plan_with_stages",
    "runner_fake_args",
    "state_with_issues",
    "state_with_review_issues",
]
