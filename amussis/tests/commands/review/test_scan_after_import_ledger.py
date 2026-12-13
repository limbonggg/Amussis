"""``--scan-after-import`` must leave the scan ledger to the real scan.

Two contracts are pinned end to end through the production doors:

* The import itself records nothing: ``scan_count``, ``last_scan``,
  ``scan_history``, and the tool/scan metadata stay exactly as the last
  real scan wrote them.
* The follow-up scan always runs and adds exactly one row — the row the
  real scan's own merge writes — not two (import-plus-scan).

Mutation-kill map:
- M1 import merge advances the ledger (the original bug) → the ledger
  equality check after the import in both tests.
- M3 the follow-up scan is skipped → the call count in
  ``test_executed_scan_after_import_adds_exactly_one_scan_row``.
- M4 import and scan each append a row (double count) → the history length
  assertion in the executed test.

Level: contract — the real ``do_import`` merge and the real
``run_followup_scan`` run; only the child process is a double at the
process seam. The double performs the same state mutation a scan
performs (``merge_scan`` plus ``save_state``), so the row counted is the
one the production merge writes. Flake controls: everything lives under
``tmp_path`` inside a ``runtime_scope``; no wall-clock, network, or
repo-root state is read; the child process never starts.
"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from amussis.app.commands.review.importing.cmd import do_import
from amussis.app.commands.review.importing.flags import ReviewImportConfig
from amussis.app.commands.review.followup_scan import (
    FollowupScanDeps,
)
from amussis.app.commands.review.followup_scan import run_followup_scan
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.state import empty_state, load_state, save_state

LAST_SCAN = "2026-11-01T12:00:00+00:00"
REVIEW_ID = "review::src/example.py::naming"
LEDGER_KEYS = (
    "scan_metadata",
    "scan_history",
    "tool_hash",
    "tool_version",
    "scan_completeness",
)


def _lang_entry(state: dict, lang: str = "python") -> dict:
    return scan_metadata_by_lang(state).get(lang, {})


def _ledger(state: dict) -> dict:
    return {key: deepcopy(state[key]) for key in LEDGER_KEYS}


def _seed_project(project_root: Path, *, queue_blocked: bool) -> tuple[Path, dict]:
    """Write a scanned state, and a blocking plan when the case needs one."""
    state_dir = project_root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": LAST_SCAN,
            "scan_count": 3,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    state["scan_history"] = [
        {"timestamp": LAST_SCAN, "lang": "python", "diff_new": 1}
    ]
    state["tool_hash"] = "deadbeef"
    state["tool_version"] = "0.1.1"
    state["scan_completeness"] = {"python": "full"}
    if queue_blocked:
        state["work_items"][REVIEW_ID] = {
            "id": REVIEW_ID,
            "detector": "review",
            "file": "src/example.py",
            "status": "open",
            "tier": 3,
            "confidence": "high",
            "summary": "Ambiguous helper name",
            "detail": {"dimension": "naming_quality"},
        }
    state_path = state_dir / "state-python.json"
    save_state(state, state_path)
    if queue_blocked:
        plan = empty_plan()
        plan["queue_order"] = [REVIEW_ID]
        plan["plan_start_scores"] = {"strict": 75.0}
        plan["refresh_state"] = {"lifecycle_phase": "execute"}
        save_plan(plan, state_dir / "plan.json")
    return state_path, state


def _write_payload(project_root: Path) -> Path:
    payload = project_root / "review.json"
    payload.write_text(
        json.dumps({"issues": [], "assessments": {"naming_quality": 100}, "dimension_judgment": {"naming_quality": {"dimension_character": "clean", "score_rationale": "evidence based fixture"}}, "dimension_notes": {"naming_quality": {"issues_preventing_higher_score": "residual debt"}}})
    )
    return payload


def _deps(project_root: Path, subprocess_run) -> FollowupScanDeps:
    return FollowupScanDeps(
        project_root=project_root,
        timeout_seconds=10,
        python_executable="python",
        subprocess_run=subprocess_run,
        timeout_error=TimeoutError,
        colorize_fn=lambda text, _tone: text,
    )


def _import_payload(
    state_path: Path,
    state: dict,
    payload: Path,
) -> None:
    do_import(
        str(payload),
        state,
        SimpleNamespace(name="python"),
        state_path,
        import_config=ReviewImportConfig(trusted_assessment_source=True),
    )


def test_followup_scan_after_import_runs_despite_queued_work(tmp_path, capsys) -> None:
    """Kills M1: the import records nothing, and the follow-up scan runs.

    A queued review item used to defer the follow-up scan; a plain scan is
    never gated now, so the child runs and adds exactly the one row its own
    merge writes.
    """
    state_path, state = _seed_project(tmp_path, queue_blocked=True)
    payload = _write_payload(tmp_path)
    before = _ledger(load_state(state_path))
    calls: list[list[str]] = []

    def run_real_scan(cmd, **_kwargs):
        calls.append(cmd)
        document = load_state(state_path)
        merge_scan(
            document,
            [],
            MergeScanOptions(lang="python", scan_path="."),
        )
        save_state(document, state_path)
        return SimpleNamespace(returncode=0)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        _import_payload(state_path, state, payload)
        assert _ledger(load_state(state_path)) == before
        code = run_followup_scan(
            lang_name="python",
            scan_path=".",
            state_file=state_path,
            deps=_deps(tmp_path, run_real_scan),
        )

    assert code == 0
    assert len(calls) == 1
    assert "deferred" not in capsys.readouterr().err.lower()
    after = load_state(state_path)
    assert _lang_entry(after)["scan_count"] == _lang_entry(before)["scan_count"] + 1
    assert len(after["scan_history"]) == len(before["scan_history"]) + 1
    assert after["subjective_assessments"]["naming_quality"]["score"] == 100.0


def test_executed_scan_after_import_adds_exactly_one_scan_row(tmp_path) -> None:
    """Kills M1/M3/M4: import + real follow-up scan adds one row, not two."""
    state_path, state = _seed_project(tmp_path, queue_blocked=False)
    payload = _write_payload(tmp_path)
    before = _ledger(load_state(state_path))
    calls: list[list[str]] = []

    def run_real_scan(cmd, **_kwargs):
        calls.append(cmd)
        document = load_state(state_path)
        new_issue = {
            "id": "unused::src/app.py::os",
            "detector": "unused",
            "file": "src/app.py",
            "tier": 2,
            "confidence": "high",
            "summary": "Unused import",
            "detail": {},
            "status": "open",
            "lang": "python",
        }
        merge_scan(
            document,
            [new_issue],
            MergeScanOptions(lang="python", scan_path="."),
        )
        save_state(document, state_path)
        return SimpleNamespace(returncode=0)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        _import_payload(state_path, state, payload)
        code = run_followup_scan(
            lang_name="python",
            scan_path=".",
            state_file=state_path,
            deps=_deps(tmp_path, run_real_scan),
        )

    assert code == 0
    assert len(calls) == 1
    assert "--state" in calls[0]
    assert str(state_path.resolve()) in calls[0]
    after = load_state(state_path)
    assert _lang_entry(after)["scan_count"] == _lang_entry(before)["scan_count"] + 1
    assert len(after["scan_history"]) == len(before["scan_history"]) + 1
    entry = after["scan_history"][-1]
    assert entry["timestamp"] == _lang_entry(after)["last_scan"]
    assert entry["lang"] == "python"
    assert entry["diff_new"] == 1
    assert "unused::src/app.py::os" in after["work_items"]
    assert after["subjective_assessments"]["naming_quality"]["score"] == 100.0
