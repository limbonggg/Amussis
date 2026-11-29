"""Exit-code taxonomy for the CLI surfaces an audit found.

``base/exception_sets.py`` and ``reference/cli.md#exit-codes`` promise four outcomes: ``0``
ok, ``1`` failure (the run could not complete), ``2`` usage (the invocation
or its input was wrong) and ``3`` blocked (a gate refused a well-formed
request).  The sites pinned here answered ``0`` or ``1`` where the taxonomy
names ``2`` or ``3``, and two of them printed the refusal on **stdout** --
where a script reading machine output would take the prose for data.

Every test names the wrong implementation it kills:

* the exit code goes back to ``1`` (or to ``0`` for a refusal);
* the error stops being ``UsageError`` / ``PlanGateBlockedError``, so the code
  stops being class-derived;
* the refusal is printed to stdout instead of raised;
* the message loses the actionable half -- the offending name, the valid set,
  the remedy.

The subprocess tests drive the real CLI, so the funnel (``CommandError`` ->
stderr + exit code) is covered the way a wrapper sees it.  The direct-call
tests pin the exact class and message at the boundary where the refusal is
raised, where the exit code is decided.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.app.commands.plan import policy_cmd as policy_cmd_mod
from amussis.app.commands.plan.override import misc as override_misc_mod
from amussis.app.commands.plan.triage import workflow as triage_workflow_mod
from amussis.app.commands.review import preflight as review_preflight_mod
from amussis.app.commands.review.batch import orchestrator as review_orchestrator_mod
from amussis.app.commands.review.batch.execution import LoadOrPreparePacketRequest
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine._plan.persistence import plan_path_for_state, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state

#: Repository root, prepended to ``PYTHONPATH`` so the child imports this
#: checkout rather than whatever ``amussis`` happens to be installed.
REPO_ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# Direct calls: the boundary where the exit code is decided.
# ---------------------------------------------------------------------------


def _packet_request(dimensions: str) -> LoadOrPreparePacketRequest:
    """A packet request for the python language with the given dimensions."""
    return LoadOrPreparePacketRequest(
        args=SimpleNamespace(packet=None, dimensions=dimensions),
        state={},
        lang=SimpleNamespace(name="python"),
        config={},
        stamp="test",
    )


def test_unknown_dimension_is_a_usage_error(capsys) -> None:
    """An unknown ``--dimensions`` value is bad input: exit 2.

    Given a language whose scored dimensions do not include the requested
    name, when the batch orchestrator validates them, then it refuses with
    exit 2 and names both the bad name and the valid set.  The refusal must
    not land on stdout: a script reading machine output there would take the
    prose for data.

    Kills: the exit code going back to ``1``, the error ceasing to be a
    ``UsageError``, and the message losing the valid set.
    """
    with pytest.raises(UsageError) as excinfo:
        review_orchestrator_mod._load_or_prepare_packet(
            _packet_request("custom_house_style")
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    message = excinfo.value.message
    assert "Invalid dimensions for language 'python': custom_house_style" in message
    assert "Valid dimensions:" in message
    assert capsys.readouterr().out == ""


def test_unknown_only_stage_is_a_usage_error() -> None:
    """An unknown ``--only-stages`` value is bad input: exit 2.

    Given a stage list naming a stage the workflow does not have, when the
    staged runner parses it, then it refuses with exit 2 and names the valid
    stages.  The caller can fix the flag and retry, which is what ``2``
    promises; ``1`` said "this run failed", which nobody can act on.

    Kills: the exit code going back to ``1`` and the error ceasing to be a
    ``UsageError``.
    """
    args = argparse.Namespace(runner="codex", only_stages="observe,invalid")

    with pytest.raises(UsageError) as excinfo:
        triage_workflow_mod._run_staged_runner(args, services=SimpleNamespace())

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "Unknown stage" in excinfo.value.message


def test_unknown_runner_is_a_usage_error() -> None:
    """An unknown ``--runner`` value is bad input: exit 2.

    The CLI's own ``--runner`` choices already refuse an unknown name, so this
    branch is the programmatic door; it must answer with the same code as the
    parser, not with a generic failure.

    Kills: the exit code going back to ``1``.
    """
    args = argparse.Namespace(runner="nope", only_stages=None)

    with pytest.raises(UsageError) as excinfo:
        triage_workflow_mod._run_staged_runner(args, services=SimpleNamespace())

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "Unknown runner" in excinfo.value.message
    assert "rovodev" in excinfo.value.message


@contextlib.contextmanager
def _no_plan_lock():
    """Stand in for the plan file lock (a filesystem side effect, nothing else)."""
    yield


def _scan_gate_plan(monkeypatch, *, scan_count_at_start: int = 0) -> dict:
    """Wire the scan-gate command to a plan with a closed scan gate."""
    plan = {
        "scan_count_at_plan_start": scan_count_at_start,
        "scan_gate_skipped": False,
    }
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(override_misc_mod, "state_path", lambda _args: Path("state.json"))
    monkeypatch.setattr(override_misc_mod, "load_state", lambda _path: {"scan_count": 0})
    monkeypatch.setattr(override_misc_mod, "plan_lock", _no_plan_lock)
    return plan


def test_scan_gate_skip_without_a_long_note_is_a_usage_error(monkeypatch, capsys) -> None:
    """``plan scan-gate --skip`` with a too-short note is bad input: exit 2.

    The note is the caller's payload and it is too short, so the request is
    well formed but its input is wrong -- exit 2, with the remedy on the
    error and nothing on stdout.

    Kills: the refusal going back to a printed message with exit 0, and the
    exit code going to ``3`` (the gate is not what refuses this; the note
    length is).
    """
    _scan_gate_plan(monkeypatch)

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_scan_gate(
            argparse.Namespace(skip=True, note="too short")
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "50 chars" in excinfo.value.message
    assert capsys.readouterr().out == ""


def test_blocked_scan_gate_is_a_gate_refusal(monkeypatch, capsys) -> None:
    """A closed scan gate is a refusal, not an answer: exit 3.

    Given a plan cycle whose gate is closed, when the operator asks whether
    the gate is open, then the command refuses with exit 3 and prints the
    remedy on stderr.  The old code printed "Scan gate: BLOCKED" and exited
    0, which a wrapper could not tell from a gate that was open.

    Kills: the exit code going back to ``0`` or to ``2``, the error ceasing to
    be a ``PlanGateBlockedError``, and the prose going back to stdout.
    """
    _scan_gate_plan(monkeypatch, scan_count_at_start=0)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_misc_mod.cmd_plan_scan_gate(
            argparse.Namespace(skip=False, note=None)
        )

    assert excinfo.value.exit_code == EXIT_BLOCKED
    message = excinfo.value.message
    assert "Scan gate: BLOCKED" in message
    # The remedy has to survive the move to stderr, or the refusal is a dead
    # end for the operator.
    assert "amussis scan" in message
    assert capsys.readouterr().out == ""


def test_policy_remove_refusal_names_the_rule_number() -> None:
    """``plan policy remove`` without a rule number names the real argument.

    The subparser takes the rule number as a POSITIONAL argument, so the old
    message ("--index is required for remove.") named a flag the command
    never had: a reader who typed it got an argparse error instead.

    Kills: the message going back to naming ``--index``.
    """
    with pytest.raises(UsageError) as excinfo:
        policy_cmd_mod._cmd_policy_remove(argparse.Namespace(rule_index=None))

    assert excinfo.value.exit_code == EXIT_USAGE
    message = excinfo.value.message
    assert "rule number is required" in message
    assert "--index" not in message


_QUEUE_CONTEXT = "amussis.app.commands.review.preflight.queue_context"


def _queue_context_with_objective_backlog() -> SimpleNamespace:
    """A queue context that reports open objective work (a closed gate)."""
    snapshot = SimpleNamespace(
        objective_in_scope_count=3,
        planned_objective_count=3,
        objective_execution_count=3,
        all_postflight_review_items=(),
    )
    return SimpleNamespace(
        plan=None,
        target_strict=95.0,
        policy=SimpleNamespace(has_objective_backlog=True, objective_count=3),
        snapshot=snapshot,
    )


def test_preflight_backlog_refusal_is_a_gate_refusal() -> None:
    """A rerun blocked by open backlog is a gate: exit 3.

    Given a state with a prior review and open objective work, when the
    rerun preflight runs without ``--force-review-rerun``, then it refuses
    with exit 3.  The class carries the code, so the exit code cannot drift
    from the taxonomy the way an ad-hoc ``exit_code=`` argument can.

    Kills: the error ceasing to be a ``PlanGateBlockedError`` and the exit
    code going back to ``1``.
    """
    state = {"subjective_assessments": {"naming_quality": {"score": 82.0}}}
    args = SimpleNamespace(
        force_review_rerun=False,
        dimensions=None,
        run_batches=False,
        external_start=False,
    )

    with patch(_QUEUE_CONTEXT, return_value=_queue_context_with_objective_backlog()):
        with pytest.raises(PlanGateBlockedError) as excinfo:
            review_preflight_mod.review_rerun_preflight(state, args)

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "rerun blocked" in excinfo.value.message


def test_preflight_docstring_names_the_exit_code_it_emits() -> None:
    """The preflight docstring must name the code the refusal really exits with.

    An audit found this docstring promising ``1`` while the code
    emitted ``3``: a reader who trusted it would retry a gate refusal as if
    it were a crash.  The docstring is the contract for anyone reading the
    source instead of the help output, so it has to agree with the code.

    Kills: the docstring going back to naming a code the implementation does
    not emit.
    """
    doc = review_preflight_mod.review_rerun_preflight.__doc__ or ""

    assert {int(code) for code in re.findall(r"code (\d+)", doc)} == {EXIT_BLOCKED}


# ---------------------------------------------------------------------------
# The CLI as a wrapper sees it: real process, real exit code, real streams.
# ---------------------------------------------------------------------------


def _scanned_project(tmp_path: Path) -> Path:
    """A Python project with a scan recorded and a plan cycle with no new scan.

    The state file is language-scoped: ``state_path`` auto-detects Python and
    reads ``.amussis/state-python.json``, so a plain ``state.json`` is
    invisible to every command.
    """
    root = tmp_path / "project"
    (root / "src").mkdir(parents=True)
    (root / "src" / "sample.py").write_text(
        "def answer():\n    return 42\n", encoding="utf-8"
    )
    state_dir = root / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["last_scan"] = "2026-01-01"
    state["scan_path"] = "."
    state["scan_count"] = 0
    (state_dir / "state-python.json").write_text(json.dumps(state), encoding="utf-8")

    plan = empty_plan()
    # The cycle started at scan 0 and no scan has run since, so the scan gate
    # is closed -- the state the refusal cases need.
    plan["scan_count_at_plan_start"] = 0
    save_plan(plan, plan_path_for_state(state_dir / "state-python.json"))
    return root


def _cli_env(root: Path, tmp_path: Path) -> dict[str, str]:
    """Return a child environment rooted entirely inside *tmp_path*."""
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(root)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_cli(
    tmp_path: Path, root: Path, *args: str
) -> subprocess.CompletedProcess[str]:
    """Run ``python -m amussis`` against the fixture project."""
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-m", "amussis", *args],
        cwd=root,
        env=_cli_env(root, tmp_path),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


def test_cli_reference_exit_code_table_lists_only_cli_codes() -> None:
    """The CLI reference must not advertise ``127`` as a CLI exit code.

    ``base/exception_sets.py`` defines no ``unavailable`` code: ``127`` is the
    review runner's per-batch ``RunnerStatus.LAUNCH_FAILED`` sentinel, and
    ``_fail_stage_and_write_summary`` converts it to a ``CommandError`` before
    the process exits. A wrapper branching on ``$? == 127`` would never fire.
    """
    cli_reference = (REPO_ROOT / "reference" / "cli.md").read_text(encoding="utf-8")
    taxonomy = cli_reference.split("### Exit codes", 1)[1].split(
        "Child processes never propagate", 1
    )[0]

    assert "| `127` |" not in taxonomy
    assert "| `130` |" in taxonomy
    assert "not a CLI exit code" in taxonomy
    assert "RunnerStatus.LAUNCH_FAILED" in taxonomy


def test_plan_scan_gate_blocked_exits_3(tmp_path: Path) -> None:
    """``plan scan-gate`` on a closed gate exits 3 with an empty stdout.

    Kills: the process exiting ``0`` while printing "Scan gate: BLOCKED",
    and the refusal prose going back to stdout.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, "plan", "scan-gate")

    assert result.returncode == EXIT_BLOCKED, result.stdout + result.stderr
    assert "Scan gate: BLOCKED" in result.stderr
    assert result.stdout == ""


def test_plan_scan_gate_skip_without_a_note_exits_2(tmp_path: Path) -> None:
    """``plan scan-gate --skip`` with a too-short note exits 2.

    Kills: the process exiting ``0`` after printing the refusal.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, "plan", "scan-gate", "--skip", "--note", "short")

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    assert "50 chars" in result.stderr
    assert result.stdout == ""


def test_plan_triage_unknown_only_stage_exits_2(tmp_path: Path) -> None:
    """``plan triage --only-stages`` with an unknown stage exits 2.

    Kills: the process exiting ``1`` for a flag value the operator can fix.
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(
        tmp_path,
        root,
        "plan",
        "triage",
        "--run-stages",
        "--runner",
        "codex",
        "--only-stages",
        "observe,not-a-stage",
    )

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    assert "Unknown stage" in result.stderr
    # The refusal belongs on stderr; stdout must not carry the prose.
    assert "Unknown stage" not in result.stdout
