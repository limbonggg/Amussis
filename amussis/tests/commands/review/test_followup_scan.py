"""The post-import follow-up scan always runs and refreshes findings."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import amussis
import pytest

from amussis.app.commands.review.followup_scan import FollowupScanDeps
from amussis.app.commands.review.followup_scan import run_followup_scan
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import run_bounded
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.state import empty_state, save_state


@pytest.fixture(autouse=True)
def _child_imports_this_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make spawned ``python -m amussis`` children import this checkout."""
    root = Path(amussis.__file__).resolve().parent.parent
    existing = os.environ.get("PYTHONPATH")
    value = str(root) if not existing else f"{root}{os.pathsep}{existing}"
    monkeypatch.setenv("PYTHONPATH", value)


def test_followup_scan_runs_and_refreshes_with_queued_work_remaining(
    set_project_root, capsys
) -> None:
    """Queued work defers lifecycle ticks, never the findings refresh."""
    project_root = set_project_root
    review_id = "review::src/example.py::naming"
    (project_root / "src").mkdir()
    (project_root / "src" / "example.py").write_text(
        "def helper():\n    return 1\n", encoding="utf-8"
    )
    state = empty_state()
    state["work_items"][review_id] = {
        "id": review_id,
        "detector": "review",
        "file": "src/example.py",
        "status": "open",
        "tier": 3,
        "confidence": "high",
        "summary": "Ambiguous helper name",
        "detail": {"dimension": "naming_quality"},
    }
    # Phase 4 single-file state: the child scan writes state.json.
    state_path = project_root / ".amussis" / "state.json"
    save_state(state, state_path)
    plan = empty_plan()
    plan["queue_order"] = [review_id]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}
    plan_path = state_path.parent / "plan.json"
    save_plan(plan, plan_path)
    scan_count_before = scan_metadata_by_lang(state).get("python", {}).get(
        "scan_count", 0
    )

    code = run_followup_scan(
        lang_name="python",
        scan_path=".",
        deps=FollowupScanDeps(
            project_root=project_root,
            timeout_seconds=60,
            python_executable=sys.executable,
            subprocess_run=subprocess.run,
            timeout_error=subprocess.TimeoutExpired,
            colorize_fn=lambda text, _tone: text,
        ),
    )

    err = capsys.readouterr().err
    assert code == 0
    assert "deferred" not in err.lower()
    from amussis.state import load_state

    after = load_state(state_path)
    assert (
        scan_metadata_by_lang(after)["python"]["scan_count"] == scan_count_before + 1
    )
    # Findings refreshed (the review record survived the merge untouched).
    assert after["work_items"][review_id]["status"] == "open"


def test_followup_scan_unsafe_shim_fails_cleanly(set_project_root, capsys) -> None:
    project_root = set_project_root

    def _refuse(*_args, **_kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    code = run_followup_scan(
        lang_name="python",
        scan_path=".",
        deps=FollowupScanDeps(
            project_root=project_root,
            timeout_seconds=60,
            python_executable=sys.executable,
            subprocess_run=_refuse,
            timeout_error=subprocess.TimeoutExpired,
            colorize_fn=lambda text, _tone: text,
        ),
    )

    err = capsys.readouterr().err
    assert code == 1
    assert "batch shim invocation refused" in err


def test_followup_scan_ignores_planted_amussis_package_in_project_root(
    set_project_root, capsys
) -> None:
    """A repo-planted ``amussis`` package must not shadow the installed one.

    The follow-up scan runs ``python -m amussis`` with cwd at the scanned
    root; without ``-P`` Python prepends cwd to sys.path and would execute
    the planted package instead of the real scan.
    """
    project_root = set_project_root
    marker = project_root / "pwned.txt"
    planted = project_root / "amussis"
    planted.mkdir()
    (planted / "__init__.py").write_text("", encoding="utf-8")
    (planted / "__main__.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('pwned', encoding='utf-8')\n",
        encoding="utf-8",
    )
    (project_root / "src").mkdir()
    (project_root / "src" / "example.py").write_text(
        "def helper():\n    return 1\n", encoding="utf-8"
    )
    state = empty_state()
    state_path = project_root / ".amussis" / "state.json"
    save_state(state, state_path)
    scan_count_before = scan_metadata_by_lang(state).get("python", {}).get(
        "scan_count", 0
    )

    code = run_followup_scan(
        lang_name="python",
        scan_path=".",
        deps=FollowupScanDeps(
            project_root=project_root,
            timeout_seconds=60,
            python_executable=sys.executable,
            subprocess_run=subprocess.run,
            timeout_error=subprocess.TimeoutExpired,
            colorize_fn=lambda text, _tone: text,
        ),
    )

    assert code == 0
    assert not marker.exists()
    from amussis.state import load_state

    after = load_state(state_path)
    assert (
        scan_metadata_by_lang(after)["python"]["scan_count"] == scan_count_before + 1
    )


def test_followup_scan_forwards_parent_consent_to_child(tmp_path):
    """CLI-only consent lives in the parent's ambient runtime; the child
    scan is a fresh process, so the established decision must be forwarded
    as argv or the child runs trusted and executes refused tools."""
    from types import SimpleNamespace

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    captured: dict = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0)

    deps = FollowupScanDeps(
        project_root=tmp_path,
        timeout_seconds=60,
        python_executable=sys.executable,
        subprocess_run=fake_run,
        timeout_error=subprocess.TimeoutExpired,
        colorize_fn=lambda text, _tone: text,
    )
    runtime = RuntimeContext(
        project_root=tmp_path,
        untrusted_project=True,
        allowed_tool_capabilities=frozenset({"cli"}),
    )
    with runtime_scope(runtime):
        code = run_followup_scan(lang_name="python", scan_path=".", deps=deps)
    assert code == 0
    cmd = captured["cmd"]
    assert "--untrusted-project" in cmd
    assert cmd.count("--allow-tool-execution") == 1
    assert cmd[cmd.index("--allow-tool-execution") + 1] == "cli"
    # The child scan inherits live streams; its output must stay visible
    # to the operator instead of being captured and discarded.
    assert captured["kwargs"]["capture_output"] is False

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        run_followup_scan(lang_name="python", scan_path=".", deps=deps)
    assert "--untrusted-project" not in captured["cmd"]
    assert "--allow-tool-execution" not in captured["cmd"]


@pytest.mark.parametrize("exit_code", [0, 3])
def test_followup_scan_bounded_child_output_stays_visible(
    tmp_path, monkeypatch, capfd, exit_code
):
    """A real bounded child runs uncaptured: FD-level output is visible.

    This is the live-output contract end to end -- the injected runner is
    the real ``run_bounded`` with ``capture_output=False``, so the child's
    stdout/stderr reach this process's streams (asserted at FD level via
    ``capfd``) rather than being swallowed into a capped result.
    """
    # Hermetic spawn contract: export the explicit sandbox marker into
    # os.environ so the production build_child_env() carries it into the
    # child; the wrapper exits 9 without it, so a marker-less spawn fails
    # this test on its exit-code assertion.
    from amussis.tests._hermetic_state import child_sandbox_env

    sandbox_env = child_sandbox_env()
    for key, value in sandbox_env.items():
        monkeypatch.setenv(key, value)
    marker_key = next(iter(sandbox_env))
    child_code = (
        "import os, sys\n"
        f"if {marker_key!r} not in os.environ: sys.exit(9)\n"
        "print('followup-live-stdout')\n"
        "print('followup-live-stderr', file=sys.stderr)\n"
        f"sys.exit({exit_code})\n"
    )
    seen: list[tuple[list[str], dict[str, object]]] = []

    def _live_runner(cmd, **kwargs):
        seen.append((list(cmd), dict(kwargs)))
        return run_bounded([sys.executable, "-P", "-c", child_code], **kwargs)

    deps = FollowupScanDeps(
        project_root=tmp_path,
        timeout_seconds=10,
        python_executable=sys.executable,
        subprocess_run=_live_runner,
        timeout_error=subprocess.TimeoutExpired,
        colorize_fn=lambda text, _tone: text,
    )
    code = run_followup_scan(lang_name="python", scan_path=".", deps=deps)

    captured = capfd.readouterr()
    assert code == exit_code
    assert seen[0][0][:4] == [sys.executable, "-P", "-m", "amussis"]
    assert seen[0][1]["capture_output"] is False
    assert "followup-live-stdout" in captured.out
    assert "followup-live-stderr" in captured.err
