"""Follow-up scans must keep the state file used for review import."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from amussis.app.commands.review.followup_scan import FollowupScanDeps, run_followup_scan


@pytest.mark.parametrize("absolute", [False, True])
def test_followup_scan_keeps_state_when_subprocess_cwd_changes(
    tmp_path, monkeypatch, absolute
):
    monkeypatch.chdir(tmp_path)
    state_file = Path(".amussis/custom scope/state-typescript.json")
    expected_state_file = state_file.resolve()
    if absolute:
        state_file = expected_state_file
    child_root = tmp_path / "project"
    subprocess_run = Mock(return_value=SimpleNamespace(returncode=0))

    code = run_followup_scan(
        lang_name="typescript",
        scan_path="src",
        state_file=state_file,
        deps=FollowupScanDeps(
            project_root=child_root,
            timeout_seconds=10,
            python_executable="python",
            subprocess_run=subprocess_run,
            timeout_error=TimeoutError,
            colorize_fn=lambda text, _style: text,
        ),
    )

    assert code == 0
    command = subprocess_run.call_args.args[0]
    assert command[command.index("--state") + 1] == str(expected_state_file)
    assert subprocess_run.call_args.kwargs["cwd"] == str(child_root)
    assert subprocess_run.call_args.kwargs["capture_output"] is False
