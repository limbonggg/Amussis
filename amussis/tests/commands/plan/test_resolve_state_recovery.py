"""End-to-end CLI recovery and refusal contracts for ``plan resolve``.

These tests drive ``python -m amussis plan resolve`` as a real subprocess so
the loader selected by the CLI, not just the handler, is exercised.  A
recoverable layout must resolve after loading its recoverable state, while a
refusal must leave every pre-existing artifact byte-identical and create no
quarantine, backup, sibling rotation, lock, or config artifact.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from amussis import state as state_mod
from amussis.engine.plan_state import empty_plan, save_plan
from amussis.tests._cli_harness import run_cli

_ATTEST = "I have actually reviewed this finding and I am not gaming the score."
_NOTE = "Verified the requested item against its recorded evidence."
_ISSUE_ID = "unused_import::src/sample.py::sample"
_SIBLING_ISSUE_ID = "unused_import::src/sample.py::sibling"
_SYNTHETIC_RUN_SCAN = "workflow::run-scan"


def _fixture_project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    return root


def _state_with_issue(issue_id: str) -> dict:
    state = state_mod.empty_state()
    state["scan_count"] = 3
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_path"] = "."
    issue = state_mod.make_issue(
        "unused_import",
        "src/sample.py",
        issue_id.rsplit("::", 1)[-1],
        tier=1,
        confidence="high",
        summary="sample finding",
    )
    assert issue["id"] == issue_id
    state["work_items"][issue_id] = issue
    return state


def _plan(*, protected: list[str] | None = None, queue: list[str] | None = None) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(queue if queue is not None else [_ISSUE_ID])
    if protected:
        plan["epic_triage_meta"] = {"protected_review_issue_ids": protected}
    return plan


def _write_state_and_plan(root: Path, state: dict, plan: dict) -> Path:
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / "state.json"
    state_mod.save_state(state, state_file)
    save_plan(plan, state_file, rotate_backup=False)
    return state_file


def _snapshot(
    root: Path, *, skip_progression: bool = True
) -> dict[str, tuple[str, bytes | str | None]]:
    entries: dict[str, tuple[str, bytes | str | None]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if skip_progression and path.name.startswith("progression.jsonl"):
            # CLI observability records every command attempt outside the
            # state/plan/backup contract under test.
            continue
        if path.is_symlink():
            entries[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            entries[relative] = ("dir", None)
        else:
            entries[relative] = ("file", path.read_bytes())
    return entries


def _progression_events(root: Path) -> list[dict]:
    path = root / ".amussis" / "progression.jsonl"
    if not path.exists():
        return []
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        event.pop("timestamp", None)
        events.append(event)
    return events


def _run_resolve(
    tmp_path: Path,
    root: Path,
    *patterns: str,
    extra: tuple[str, ...] = (),
):
    return run_cli(
        tmp_path,
        root,
        "plan",
        "resolve",
        *patterns,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        *extra,
    )


def _seed_legacy_sibling(root: Path, *, plan: dict | None = None) -> tuple[Path, Path]:
    state_file = _write_state_and_plan(
        root,
        _state_with_issue(_ISSUE_ID),
        plan or _plan(),
    )
    sibling = state_file.with_name("state-python.json")
    state_mod.save_state(_state_with_issue(_SIBLING_ISSUE_ID), sibling)
    return state_file, sibling


def _seed_corrupt_primary_with_backup(
    root: Path, *, plan: dict | None = None
) -> tuple[Path, Path, bytes]:
    state_file = _write_state_and_plan(
        root,
        _state_with_issue(_ISSUE_ID),
        plan or _plan(),
    )
    backup = state_file.with_name("state.json.bak")
    backup.write_bytes(state_file.read_bytes())
    corrupt = b'{"version": 7, "broken": '
    state_file.write_bytes(corrupt)
    return state_file, backup, corrupt


def _state_work_items(state_file: Path) -> dict:
    document = json.loads(state_file.read_text(encoding="utf-8"))
    return document.get("work_items", document.get("issues", {}))


@pytest.mark.parametrize("mixed", [False, True])
def test_cli_forward_incompatible_sibling_refuses_before_lock_or_write(
    tmp_path: Path, mixed: bool
) -> None:
    root = _fixture_project(tmp_path)
    state_file = _write_state_and_plan(
        root,
        _state_with_issue(_ISSUE_ID),
        _plan(queue=["workflow::communicate-score", _ISSUE_ID]),
    )
    sibling = state_file.with_name("state-python.json")
    future = _state_with_issue(_SIBLING_ISSUE_ID)
    future_plan = _plan(queue=["review::future::1"])
    future_plan["version"] = 99
    future["plan"] = future_plan
    sibling.write_text(json.dumps(future), encoding="utf-8")
    before = _snapshot(root, skip_progression=False)
    patterns = ["workflow::communicate-score"]
    if mixed:
        patterns.append(_ISSUE_ID)

    result = _run_resolve(tmp_path, root, *patterns)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "newer amussis version" in result.stdout + result.stderr
    assert "Resolved:" not in result.stdout
    assert _snapshot(root, skip_progression=False) == before


def test_cli_mixed_success_snapshots_backup_and_progression(tmp_path: Path) -> None:
    root = _fixture_project(tmp_path)
    plan = _plan(queue=["workflow::communicate-score", _ISSUE_ID])
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "postflight_scan_completed_at_scan_count": 3,
    }
    state_file = _write_state_and_plan(root, _state_with_issue(_ISSUE_ID), plan)
    before_state = state_file.read_bytes()

    result = _run_resolve(tmp_path, root, "workflow::communicate-score", _ISSUE_ID)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Resolved: workflow::communicate-score" in result.stdout
    assert "Resolved 1 issue(s) as fixed:" in result.stdout
    assert state_file.with_suffix(".json.bak").read_bytes() == before_state
    document = json.loads(state_file.read_text(encoding="utf-8"))
    assert document["work_items"][_ISSUE_ID]["status"] == "fixed"
    assert document["plan"]["queue_order"] == []
    actions = [entry.get("action") for entry in document["plan"]["execution_log"]]
    assert "done" in actions
    assert "resolve" in actions
    events = _progression_events(root)
    assert [event["event_type"] for event in events] == [
        "execution_drain",
        "entered_planning_mode",
        "command_attempt",
    ]
    assert events[0]["payload"]["issue_ids"] == [_ISSUE_ID]


def test_cli_mixed_queue_drain_refusal_leaves_every_artifact_untouched(
    tmp_path: Path,
) -> None:
    """Draining the queue must not authorize a real half that reconcile refuses."""
    root = _fixture_project(tmp_path)
    plan = _plan(queue=[_SYNTHETIC_RUN_SCAN])
    plan["refresh_state"] = {"postflight_scan_completed_at_scan_count": 3}
    _write_state_and_plan(root, _state_with_issue(_ISSUE_ID), plan)
    before = _snapshot(root, skip_progression=False)

    result = _run_resolve(tmp_path, root, _SYNTHETIC_RUN_SCAN, _ISSUE_ID)

    assert result.returncode == 3, result.stdout + result.stderr
    assert "Resolved:" not in result.stdout
    assert _snapshot(root, skip_progression=False) == before


@pytest.mark.parametrize("layout", ["legacy-sibling", "corrupt-backup"])
def test_cli_resolve_succeeds_on_recoverable_layout(tmp_path: Path, layout: str) -> None:
    root = _fixture_project(tmp_path)
    if layout == "legacy-sibling":
        state_file, sibling = _seed_legacy_sibling(root)
        sibling_before = sibling.read_bytes()
    else:
        state_file, backup, _corrupt = _seed_corrupt_primary_with_backup(root)
        backup_before = backup.read_bytes()

    result = _run_resolve(tmp_path, root, _ISSUE_ID)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Resolved 1 issue(s) as fixed:" in result.stdout
    assert _ISSUE_ID in result.stdout
    assert _state_work_items(state_file)[_ISSUE_ID]["status"] == "fixed"
    if layout == "legacy-sibling":
        assert not sibling.exists()
        assert sibling.with_name("state-python.json.bak").read_bytes() == sibling_before
        assert _SIBLING_ISSUE_ID in _state_work_items(state_file)
    else:
        assert backup.exists()
        assert backup.read_bytes() == backup_before
        quarantined = state_file.with_name("state.json.corrupted")
        assert quarantined.exists()
        assert quarantined.read_bytes() == b'{"version": 7, "broken": '


@pytest.mark.parametrize("layout", ["legacy-sibling", "corrupt-backup"])
@pytest.mark.parametrize(
    ("patterns", "plan_factory", "expected_code", "expected_stderr"),
    [
        (
            ("unused_import::src/sample.py::missing",),
            lambda: _plan(),
            2,
            "No open issues matching",
        ),
        (
            (_ISSUE_ID,),
            lambda: _plan(protected=[_ISSUE_ID]),
            3,
            "Cannot resolve protected review item(s)",
        ),
        (
            (_SYNTHETIC_RUN_SCAN, _ISSUE_ID),
            lambda: _plan(queue=[_SYNTHETIC_RUN_SCAN, _ISSUE_ID]),
            3,
            "amussis scan",
        ),
        (
            (_SYNTHETIC_RUN_SCAN,),
            lambda: _plan(queue=[_SYNTHETIC_RUN_SCAN]),
            3,
            "amussis scan",
        ),
    ],
)
def test_cli_resolve_refusal_leaves_recoverable_layout_untouched(
    tmp_path: Path,
    layout: str,
    patterns: tuple[str, ...],
    plan_factory,
    expected_code: int,
    expected_stderr: str,
) -> None:
    root = _fixture_project(tmp_path)
    plan = plan_factory()
    if layout == "legacy-sibling":
        _seed_legacy_sibling(root, plan=plan)
    else:
        _seed_corrupt_primary_with_backup(root, plan=plan)
    for lock in (root / ".amussis").glob("*.lock"):
        lock.unlink()
    before = _snapshot(root)
    operator_config = tmp_path / "operator-config.json"

    result = _run_resolve(tmp_path, root, *patterns)

    assert result.returncode == expected_code, result.stdout + result.stderr
    assert expected_stderr in result.stderr
    assert "Resolved" not in result.stdout
    assert _snapshot(root) == before
    assert not any((root / ".amussis").glob("state.json.lock"))
    assert not (root / ".amussis" / "config.json").exists()
    assert not operator_config.exists()


@pytest.mark.parametrize("layout", ["legacy-sibling", "corrupt-backup"])
def test_cli_resolve_synthetic_only_workflow_succeeds_on_recoverable_layout(
    tmp_path: Path, layout: str
) -> None:
    root = _fixture_project(tmp_path)
    plan = _plan(queue=["workflow::communicate-score"])
    if layout == "legacy-sibling":
        state_file, sibling = _seed_legacy_sibling(root, plan=plan)
        sibling_before = sibling.read_bytes()
    else:
        state_file, backup, _corrupt = _seed_corrupt_primary_with_backup(
            root, plan=plan
        )
        backup_before = backup.read_bytes()

    result = _run_resolve(tmp_path, root, "workflow::communicate-score")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Resolved: workflow::communicate-score" in result.stdout
    if layout == "legacy-sibling":
        assert not sibling.exists()
        assert sibling.with_name("state-python.json.bak").read_bytes() == sibling_before
        assert _SIBLING_ISSUE_ID in _state_work_items(state_file)
    else:
        assert backup.exists()
        assert backup.read_bytes() == backup_before
        quarantined = state_file.with_name("state.json.corrupted")
        assert quarantined.exists()
        assert quarantined.read_bytes() == b'{"version": 7, "broken": '


@pytest.mark.parametrize("layout", ["legacy-sibling", "corrupt-backup"])
def test_cli_resolve_mixed_workflow_succeeds_on_recoverable_layout(
    tmp_path: Path, layout: str
) -> None:
    root = _fixture_project(tmp_path)
    plan = _plan(queue=["workflow::communicate-score", _ISSUE_ID])
    if layout == "legacy-sibling":
        state_file, sibling = _seed_legacy_sibling(root, plan=plan)
        sibling_before = sibling.read_bytes()
    else:
        state_file, backup, _corrupt = _seed_corrupt_primary_with_backup(
            root, plan=plan
        )
        backup_before = backup.read_bytes()

    result = _run_resolve(tmp_path, root, "workflow::communicate-score", _ISSUE_ID)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Resolved: workflow::communicate-score" in result.stdout
    assert "Resolved 1 issue(s) as fixed:" in result.stdout
    assert _state_work_items(state_file)[_ISSUE_ID]["status"] == "fixed"
    if layout == "legacy-sibling":
        assert not sibling.exists()
        assert sibling.with_name("state-python.json.bak").read_bytes() == sibling_before
        assert _SIBLING_ISSUE_ID in _state_work_items(state_file)
    else:
        assert backup.exists()
        assert backup.read_bytes() == backup_before
        quarantined = state_file.with_name("state.json.corrupted")
        assert quarantined.exists()
        assert quarantined.read_bytes() == b'{"version": 7, "broken": '


@pytest.mark.parametrize("layout", ["legacy-sibling", "corrupt-backup"])
def test_cli_resolve_synthetic_only_workflow_gate_leaves_layout_untouched(
    tmp_path: Path, layout: str
) -> None:
    root = _fixture_project(tmp_path)
    plan = _plan(queue=["workflow::score-checkpoint"])
    if layout == "legacy-sibling":
        _seed_legacy_sibling(root, plan=plan)
    else:
        _seed_corrupt_primary_with_backup(root, plan=plan)
    for lock in (root / ".amussis").glob("*.lock"):
        lock.unlink()
    before = _snapshot(root)

    result = _run_resolve(tmp_path, root, "workflow::score-checkpoint")

    assert result.returncode == 3, result.stdout + result.stderr
    assert "Workflow resolution was blocked" in result.stderr
    assert "triage not complete" in result.stdout
    assert "Resolved" not in result.stdout
    assert _snapshot(root) == before
    assert not any((root / ".amussis").glob("*.lock"))
