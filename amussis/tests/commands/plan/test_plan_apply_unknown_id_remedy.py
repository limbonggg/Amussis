"""`plan apply` must name a remedy for ids that are not queueable yet.

New findings appear in `plan queue` from state, but they are not in the plan
document until triage or promotion, so `plan apply` refuses them as unknown.
The refusal names the promotion command instead of leaving the operator to
guess how a visible id becomes applicable.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis.engine._state.schema import empty_state
from amussis.engine.plan_state import empty_plan, save_plan
from amussis.tests._cli_harness import run_cli, write_tree

_ISSUE_ID = "detector::src/sample.py::new-finding"


def _seeded_project(tmp_path: Path) -> tuple[Path, Path]:
    root = write_tree(
        tmp_path / "project",
        {"src/sample.py": "def answer():\n    return 42\n"},
    )
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": "2026-01-01",
            "scan_count": 1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    state["work_items"][_ISSUE_ID] = {
        "id": _ISSUE_ID,
        "status": "open",
        "detector": "detector",
        "file": "src/sample.py",
        "summary": "new finding",
        "confidence": "high",
        "tier": 3,
        "detail": {},
        "work_item_kind": "mechanical_defect",
        "origin": "scan",
        "reopen_count": 0,
    }
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    save_plan(empty_plan(), state_file)

    payload = tmp_path / "payload.json"
    payload.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "actions": [
                    {"action": "queue", "ids": [_ISSUE_ID], "position": "top"}
                ],
            }
        ),
        encoding="utf-8",
    )
    return root, payload


def test_unknown_id_error_names_plan_promote(tmp_path: Path) -> None:
    root, payload = _seeded_project(tmp_path)

    queued = run_cli(tmp_path, root, "plan", "queue", "--format", "json")
    assert queued.returncode == 0, queued.stdout + queued.stderr
    queued_ids = {item["id"] for item in json.loads(queued.stdout)["items"]}
    assert _ISSUE_ID in queued_ids

    applied = run_cli(tmp_path, root, "plan", "apply", str(payload))

    assert applied.returncode == 2, applied.stdout + applied.stderr
    assert _ISSUE_ID in applied.stderr
    assert "plan promote <id> top" in applied.stderr
    assert "one id per command" not in applied.stderr
