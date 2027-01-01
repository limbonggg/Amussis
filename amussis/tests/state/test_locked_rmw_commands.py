"""Regression: a concurrent writer between a command's load and save survives.

Before the fix, ``resolve`` did ``load_state`` -> mutate -> raw ``save_state``.
A ``scan`` that committed in that gap wrote to disk and was then overwritten
wholesale by the stale document. The command exited 0.

These tests drive the real ``cmd_resolve`` path against a real state file. A
child process runs a concurrent ``mutate_state`` (the same door a scan uses):
the command-side hook signals it once the command has loaded and mutated, then
the child commits. Post-fix the child can only complete its write after the
locked door releases, so both updates reach disk; pre-fix the child's write
lands in the gap and the stale save clobbers it.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.triage.stages.strategize as strategize_mod
import amussis.app.commands.resolve.cmd as resolve_mod
import amussis.app.commands.resolve.output as resolve_output_mod
from amussis.app.commands.resolve.living_plan import ClusterContext
import amussis.intelligence.narrative.core as narrative_mod
from amussis import state as state_mod
from amussis.engine._plan.schema.constants import TRIAGE_STAGE_IDS
from amussis.engine._plan.persistence import load_plan, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]


def _seed_state(path: Path, *, issue_id: str = "smells::a.py::hot") -> None:
    state = empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 1
    state["work_items"][issue_id] = state_mod.make_issue(
        "smells",
        "a.py",
        "hot",
        tier=2,
        confidence="high",
        summary="long method",
    )
    save_state(state, path)


def _concurrent_scan(state_file: Path, ready: Path, done: Path) -> subprocess.Popen:
    """A second process committing a scan-style update through the real door."""
    script = textwrap.dedent(
        """
        import sys, time
        from pathlib import Path
        from amussis.engine._state.persistence import mutate_state
        from amussis.engine.contracts.state_reads import scan_count_for_lang

        state_file = Path(sys.argv[1])
        ready = Path(sys.argv[2])
        done = Path(sys.argv[3])
        deadline = time.monotonic() + 60
        while not ready.exists():
            if time.monotonic() > deadline:
                raise SystemExit("timed out waiting for ready")
            time.sleep(0.01)

        def scan_update(state):
            state["scan_count"] = scan_count_for_lang(state) + 100
            state["work_items"]["scan::concurrent"] = {
                "id": "scan::concurrent",
                "detector": "smells",
                "status": "open",
                "tier": 3,
                "confidence": "high",
                "summary": "finding from a concurrent scan",
            }

        mutate_state(scan_update, state_file, timeout=25)
        done.write_text("done")
        """
    )
    env = dict(os.environ, PYTHONPATH=str(REPO_ROOT))
    return subprocess.Popen(
        [sys.executable, "-c", script, str(state_file), str(ready), str(done)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(REPO_ROOT),
    )


def _wait_for(path: Path, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.01)
    return path.exists()


@pytest.fixture
def silent_resolve_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub resolve's display, plan and narrative side effects."""
    monkeypatch.setattr(resolve_mod, "_check_queue_order_guard", lambda *_a, **_k: False)
    monkeypatch.setattr(resolve_mod, "require_triage_current_or_exit", lambda **_k: None)
    monkeypatch.setattr(
        resolve_mod,
        "update_living_plan_after_resolve",
        lambda **_k: (None, ClusterContext(None, False, 0)),
    )
    monkeypatch.setattr(
        resolve_output_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "render_commit_guidance", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "_print_subjective_reset_hint", lambda **_k: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "_print_next_command", lambda *_args, **_kwargs: ""
    )
    monkeypatch.setattr(
        resolve_output_mod, "_write_resolve_query_entry", lambda _ctx: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "print_fixed_next_user_message", lambda **_k: None
    )
    monkeypatch.setattr(resolve_output_mod, "resolve_lang", lambda _args: None)
    monkeypatch.setattr(
        narrative_mod,
        "compute_narrative",
        lambda *_a, **_k: {"milestone": None},
    )


def test_resolve_commit_preserves_a_concurrent_scan_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, silent_resolve_command
) -> None:
    state_file = tmp_path / "state.json"
    _seed_state(state_file)
    ready = tmp_path / "ready"
    done = tmp_path / "done"

    real_resolve = resolve_mod._resolve_all_patterns

    def _signal_then_resolve(state, args, **kwargs):
        ready.write_text("ready")
        _wait_for(done, timeout=2.0)
        return real_resolve(state, args, **kwargs)

    monkeypatch.setattr(resolve_mod, "_resolve_all_patterns", _signal_then_resolve)
    monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)

    child = _concurrent_scan(state_file, ready, done)
    try:
        resolve_mod.cmd_resolve(
            type(
                "Args",
                (),
                {
                    "status": "fixed",
                    "note": "Refactored the module to use proper dependency injection",
                    "attest": "I have actually fixed this and I am not gaming the score.",
                    "patterns": ["smells::*"],
                    "lang": None,
                    "path": ".",
                    "state": str(state_file),
                },
            )()
        )
    finally:
        child.wait(timeout=30)

    disk = load_state(state_file)
    assert disk["scan_metadata"]["unknown"]["scan_count"] == 101
    assert "scan::concurrent" in disk["work_items"]
    assert disk["work_items"]["smells::a.py::hot"]["status"] == "fixed"


def test_strategize_commit_preserves_a_concurrent_scan_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Same interleaving through ``plan triage --stage strategize``.

    The stage's commit ``collect_strategist_input`` hook runs after the
    command loaded state/plan and before its saves in both versions, so the
    child's write lands in exactly the gap that used to be lost.
    """

    state_file = tmp_path / "state.json"
    _seed_state(state_file)
    stale_state_doc = load_state(state_file)
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {}}
    plan_path = tmp_path / "plan.json"
    save_plan(plan, plan_path)

    ready = tmp_path / "ready"
    done = tmp_path / "done"

    def _signal_then_collect(*_args, **_kwargs):
        ready.write_text("ready")
        _wait_for(done, timeout=2.0)
        return SimpleNamespace(
            rework_loops=[],
            score_trajectory=SimpleNamespace(trend="stable"),
            debt_trajectory=SimpleNamespace(trend="stable"),
        )

    monkeypatch.setattr(strategize_mod, "collect_strategist_input", _signal_then_collect)
    monkeypatch.setattr(strategize_mod, "load_progression", lambda: [])
    monkeypatch.setattr(strategize_mod, "append_progression_event", lambda _event: None)

    briefing = {
        "score_trend": "stable",
        "debt_trend": "stable",
        "executive_summary": "x" * 120,
        "observe_guidance": "y" * 60,
        "reflect_guidance": "z" * 60,
        "organize_guidance": "o" * 60,
        "sense_check_guidance": "s" * 60,
        "focus_dimensions": [{"name": "naming"}],
        "strategic_issues": [
            {
                "identifier": "dup_check",
                "summary": "unify duplicate detection",
                "priority": "high",
                "recommendation": "consolidate into one detector",
                "dimensions_affected": ["naming"],
            }
        ],
    }

    services = SimpleNamespace(
        command_runtime=lambda _a: SimpleNamespace(
            state=stale_state_doc, state_path=state_file
        ),
        load_plan=lambda: load_plan(plan_path),
        save_plan=lambda _p: save_plan(_p, plan_path),
        append_log_entry=lambda *_a, **_k: None,
    )

    child = _concurrent_scan(state_file, ready, done)
    try:
        strategize_mod.cmd_stage_strategize(
            argparse.Namespace(report=json.dumps(briefing), attestation=None),
            services=services,
        )
    finally:
        child.wait(timeout=30)

    disk = load_state(state_file)
    assert disk["scan_metadata"]["unknown"]["scan_count"] == 101
    assert "scan::concurrent" in disk["work_items"]
    assert "strategy::dup_check" in disk["work_items"]
    persisted_plan = load_plan(plan_path)
    strategize_record = persisted_plan["epic_triage_meta"]["triage_stages"]["strategize"]
    assert strategize_record["score_trend"] == "stable"
    assert strategize_record["report"] == json.dumps(briefing)
    # Recording strategize no longer fabricates a confirmation.
    assert "confirmed_at" not in strategize_record
    assert "confirmed_text" not in strategize_record
