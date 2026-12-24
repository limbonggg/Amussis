"""CLI contracts for synthetic workflow actions and enumerable queue rows."""

import json
import sys
from pathlib import Path

from amussis import cli
from amussis.app.commands.plan import queue_render
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state


RUN_SCAN_ID = "workflow::run-scan"


def _write_run_scan_project(root: Path) -> None:
    """Create a scanned project whose only next action is a post-flight scan."""
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True)
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_count": 1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    state["scan_count"] = 1
    state["last_scan"] = "2026-01-01T00:00:00+00:00"

    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"] = {"lifecycle_phase": "plan"}
    # Keep plan metadata present without making the synthesized run-scan ID
    # resolvable. This exercises the generic execution prompt as well as the
    # workflow card itself.
    plan["overrides"] = {
        "missing::src/a.py::x": {"issue_id": "missing::src/a.py::x"}
    }
    state["plan"] = plan
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")


def _run_cli(monkeypatch, root: Path, argv: list[str]) -> int:
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["amussis", "--lang", "python", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_next_run_scan_offers_action_not_resolve(
    monkeypatch, tmp_path, capsys
) -> None:
    """A served scan action must not advertise a resolve operation."""
    _write_run_scan_project(tmp_path)

    assert _run_cli(monkeypatch, tmp_path, ["next"]) == 0
    next_output = capsys.readouterr().out
    assert "Action: amussis scan" in next_output
    assert RUN_SCAN_ID not in next_output
    assert "amussis plan resolve" not in next_output

    # The action is not a completed defect. Resolve must remain a refusal,
    # rather than turning the scan-required item into a false completion.
    resolve_exit = _run_cli(
        monkeypatch,
        tmp_path,
        [
            "plan",
            "resolve",
            RUN_SCAN_ID,
            "--note",
            "I ran the required post-flight scan",
            "--confirm",
        ],
    )
    resolve_output = capsys.readouterr()
    assert resolve_exit == 3
    combined = resolve_output.out + resolve_output.err
    assert "amussis scan" in combined
    assert "Unknown synthetic id(s)" not in combined


def test_plan_queue_top_zero_exposes_complete_stable_id(
    monkeypatch, tmp_path, capsys
) -> None:
    """The compact table must carry an untruncated ID suitable for joining."""
    _write_run_scan_project(tmp_path)

    assert _run_cli(monkeypatch, tmp_path, ["plan", "queue", "--top", "0"]) == 0
    output = capsys.readouterr().out
    header = next(
        line
        for line in output.splitlines()
        if "Confidence" in line and "Summary" in line
    )
    assert "ID" in header
    row = next(line for line in output.splitlines() if "post-flight scan" in line)
    assert RUN_SCAN_ID in row


def test_queue_rows_do_not_truncate_long_ids() -> None:
    """The identifier column is not subject to the summary width limit."""
    item_id = "smells::src/" + "x" * 80 + "::function"
    item = {
        "id": item_id,
        "summary": "A summary that may still be compacted",
        "detector": "smells",
        "confidence": "high",
    }

    rows = queue_render._build_rows([item])

    assert rows[0][-1] == item_id
