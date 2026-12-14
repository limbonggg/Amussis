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
from amussis.app.commands.plan.override import plan_verbs as override_misc_mod
from amussis.app.commands.review import preflight as review_preflight_mod
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine._plan.persistence import plan_path_for_state, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state

REPO_ROOT = Path(__file__).resolve().parents[3]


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


def test_scan_gate_skip_without_a_note_is_a_usage_error(monkeypatch, capsys) -> None:
    """``plan scan-gate --skip`` with no note is bad input: exit 2.

    The note is the caller's payload and it is missing, so the request is
    well formed but its input is wrong -- exit 2, with the remedy on the
    error and nothing on stdout. Presence only: a short non-empty note is
    accepted (no length quota).

    Kills: the refusal going back to a printed message with exit 0, and the
    exit code going to ``3`` (the gate is not what refuses this; the missing
    note is).
    """
    plan = _scan_gate_plan(monkeypatch)

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_scan_gate(
            argparse.Namespace(skip=True, note="   ")
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "requires --note explaining why" in excinfo.value.message
    assert capsys.readouterr().out == ""

    override_misc_mod.cmd_plan_scan_gate(
        argparse.Namespace(skip=True, note="too short")
    )
    assert "marked as satisfied" in capsys.readouterr().out
    assert plan["scan_gate_skipped"] is True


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

    ``base/exception_sets.py`` defines no ``unavailable`` code: ``127``/``124``
    are shell conventions for launch failure/timeout, not CLI results. A
    wrapper branching on ``$? == 127`` would never fire.
    """
    cli_reference = (REPO_ROOT / "reference" / "cli.md").read_text(encoding="utf-8")
    taxonomy = cli_reference.split("### Exit codes", 1)[1].split(
        "Child processes never propagate", 1
    )[0]

    assert "| `127` |" not in taxonomy
    assert "| `130` |" in taxonomy
    assert "not a CLI exit code" in taxonomy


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
    """``plan scan-gate --skip`` with no note exits 2.

    Kills: the process exiting ``0`` after printing the refusal, and a
    length quota coming back (a short non-empty note is accepted).
    """
    root = _scanned_project(tmp_path)

    result = _run_cli(tmp_path, root, "plan", "scan-gate", "--skip")

    assert result.returncode == EXIT_USAGE, result.stdout + result.stderr
    assert "requires --note explaining why" in result.stderr
    assert result.stdout == ""

    ok = _run_cli(tmp_path, root, "plan", "scan-gate", "--skip", "--note", "short")
    assert ok.returncode == 0, ok.stdout + ok.stderr


