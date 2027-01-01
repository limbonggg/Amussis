"""Workflow observability pins: command_attempt capture + `dev workflow`.

Funnel tests drive ``amussis.cli.main`` with a stubbed handler (the
established ``_resolve_handler`` seam) inside a throwaway project, so the
real registry and trust gates still run. Metrics tests use a crafted
progression history.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis import cli as cli_mod
import amussis.app.commands.dev_workflow as dev_workflow_mod
from amussis.app.commands.dev import cmd_dev
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    PlanGateBlockedError,
    UsageError,
)
from amussis.base.output.pipe_guard import BROKEN_PIPE_EXIT
from amussis.cli import create_parser
from amussis.engine._state import progression_io
from amussis.engine._state.progression_io import record_command_attempt


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _attempts(project: Path) -> list[dict]:
    target = project / ".amussis" / "progression.jsonl"
    if not target.exists():
        return []
    return [
        json.loads(line)
        for line in target.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _run_main(monkeypatch, project: Path, argv: list[str], handler) -> None:
    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", argv)
    cli_mod.main()


def _project(tmp_path: Path, *, state_dir: bool = True) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    if state_dir:
        (project / ".amussis").mkdir()
    return project


def _project_snapshot(project: Path) -> dict[str, tuple[str, bytes | str | None]]:
    """Capture every artifact under *project* to prove a refusal wrote nothing."""
    entries: dict[str, tuple[str, bytes | str | None]] = {}
    for path in sorted(project.rglob("*")):
        relative = path.relative_to(project).as_posix()
        if path.is_symlink():
            entries[relative] = ("link", str(path.readlink()))
        elif path.is_dir():
            entries[relative] = ("dir", None)
        else:
            entries[relative] = ("file", path.read_bytes())
    return entries


# --------------------------------------------------------------------------
# recorder unit pins
# --------------------------------------------------------------------------


def test_recorder_writes_envelope_without_optional_keys(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    record_command_attempt(
        command="plan",
        subcommand="resolve",
        outcome="blocked_gate",
        exit_code=3,
        error_code="triage_required",
        state_dir=state_dir,
        timestamp="2026-01-01T00:00:00+00:00",
    )
    events = _attempts(tmp_path)
    assert events == [{
        "schema_version": 1,
        "event_type": "command_attempt",
        "timestamp": "2026-01-01T00:00:00+00:00",
        "command": "plan",
        "outcome": "blocked_gate",
        "exit_code": 3,
        "subcommand": "resolve",
        "error_code": "triage_required",
    }]


def test_recorder_never_creates_state_dir(tmp_path: Path) -> None:
    missing = tmp_path / ".amussis"
    record_command_attempt(
        command="status",
        subcommand=None,
        outcome="success",
        exit_code=0,
        state_dir=missing,
    )
    assert not missing.exists()


def test_recorder_never_follows_symlinked_state_dir(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    record_command_attempt(
        command="status",
        subcommand=None,
        outcome="success",
        exit_code=0,
        state_dir=link,
    )
    assert not (real / "progression.jsonl").exists()


def test_recorder_never_follows_symlinked_progression_file(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    outside = tmp_path / "outside.jsonl"
    outside.write_text("", encoding="utf-8")
    (state_dir / "progression.jsonl").symlink_to(outside)
    record_command_attempt(
        command="status",
        subcommand=None,
        outcome="failure",
        exit_code=1,
        state_dir=state_dir,
    )
    assert outside.read_text(encoding="utf-8") == ""


def test_recorder_swallows_append_failures(tmp_path: Path, monkeypatch) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()

    def _boom(*_args, **_kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(progression_io, "append_progression_event", _boom)
    # Must not raise: observability never breaks the product.
    assert (
        record_command_attempt(
            command="status",
            subcommand=None,
            outcome="success",
            exit_code=0,
            state_dir=state_dir,
        )
        is None
    )


# --------------------------------------------------------------------------
# funnel pins (fail-pre / pass-post)
# --------------------------------------------------------------------------


def test_funnel_records_blocked_gate_attempt(tmp_path: Path, monkeypatch) -> None:
    project = _project(tmp_path)

    def handler(_args):
        raise PlanGateBlockedError("triage incomplete")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["command"] == "status"
    assert attempt["outcome"] == "blocked_gate"
    assert attempt["exit_code"] == EXIT_BLOCKED
    assert attempt["error_code"] == "blocked"
    assert "subcommand" not in attempt


def test_funnel_records_usage_error_attempt(tmp_path: Path, monkeypatch) -> None:
    project = _project(tmp_path)

    def handler(_args):
        raise UsageError("bad invocation")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    assert attempts[0]["outcome"] == "usage_error"
    assert attempts[0]["exit_code"] == EXIT_USAGE
    assert attempts[0]["error_code"] == "usage"


def test_argparse_usage_error_records_attempt(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """A real bad flag exits 2 from argparse before any dest exists; the
    identifiable command is recorded and argparse's own stderr/exit are
    unchanged (argv is read-only here — the flag text is never stored)."""
    project = _project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status", "--bogus-flag"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert "unrecognized arguments" in capsys.readouterr().err
    raw = (project / ".amussis" / "progression.jsonl").read_text(encoding="utf-8")
    assert "--bogus-flag" not in raw
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["command"] == "status"
    assert attempt["outcome"] == "usage_error"
    assert attempt["exit_code"] == EXIT_USAGE
    assert attempt["error_code"] == "usage"
    assert "subcommand" not in attempt


def test_argparse_usage_error_never_creates_state_dir(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path, state_dir=False)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status", "--bogus-flag"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()
    assert excinfo.value.code == EXIT_USAGE
    assert not (project / ".amussis").exists()


def test_unknown_command_argparse_error_records_nothing(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "boguscmd"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()
    assert excinfo.value.code == EXIT_USAGE
    assert _attempts(project) == []


def test_funnel_records_dead_stderr_exit_141_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    """A dead stderr turns process exit 141, and the attempt records it."""
    project = _project(tmp_path)

    class _FdBackedDeadStderr:
        def __init__(self, stream) -> None:
            self._stream = stream

        def isatty(self) -> bool:
            return False

        def write(self, text: str) -> int:
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self) -> None:
            self._stream.flush()

        def fileno(self) -> int:
            return self._stream.fileno()

    def handler(_args):
        sys.stderr.write("diagnostic")

    with open(tmp_path / "stderr.log", "w", encoding="utf-8") as backing:
        monkeypatch.setattr(sys, "stderr", _FdBackedDeadStderr(backing))
        monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
        monkeypatch.chdir(project)
        monkeypatch.setattr(sys, "argv", ["amussis", "status"])
        with pytest.raises(SystemExit) as excinfo:
            cli_mod.main()

    assert excinfo.value.code == BROKEN_PIPE_EXIT
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["command"] == "status"
    assert attempt["outcome"] == "failure"
    assert attempt["exit_code"] == BROKEN_PIPE_EXIT
    assert "error_code" not in attempt


def test_funnel_records_success_attempt(tmp_path: Path, monkeypatch) -> None:
    project = _project(tmp_path)
    ran = []

    def handler(_args):
        ran.append(True)

    _run_main(monkeypatch, project, ["amussis", "status"], handler)

    assert ran == [True]
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    assert attempts[0]["outcome"] == "success"
    assert attempts[0]["exit_code"] == 0
    assert "error_code" not in attempts[0]


def test_funnel_attempt_carries_no_argument_content(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    secret = "ATTESTATION-SECRET-TEXT-42"

    def handler(_args):
        raise UsageError("stage refused")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis", "plan", "triage",
            "--stage", "strategize",
            "--attestation", secret,
        ],
    )
    with pytest.raises(SystemExit):
        cli_mod.main()

    raw = (project / ".amussis" / "progression.jsonl").read_text(encoding="utf-8")
    assert secret not in raw
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert len(attempts) == 1
    attempt = attempts[0]
    assert attempt["command"] == "plan"
    # Stage comes from the choices-constrained dest, not argument content.
    assert attempt["subcommand"] == "triage/strategize"
    assert set(attempt) <= {
        "schema_version", "event_type", "timestamp", "command",
        "subcommand", "outcome", "exit_code", "error_code",
    }


def test_unwritable_progression_does_not_change_refusal(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    project = _project(tmp_path)

    def _boom(*_args, **_kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(progression_io, "append_progression_event", _boom)

    def handler(_args):
        raise UsageError("still refused")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert "still refused" in capsys.readouterr().err


def test_unwritable_progression_does_not_change_success(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)

    def _boom(*_args, **_kwargs):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(progression_io, "append_progression_event", _boom)
    ran = []
    _run_main(
        monkeypatch, project, ["amussis", "status"], lambda _args: ran.append(True)
    )
    assert ran == [True]
    assert not (project / ".amussis" / "progression.jsonl").exists()


def test_funnel_skips_recording_without_state_dir(tmp_path: Path, monkeypatch) -> None:
    project = _project(tmp_path, state_dir=False)
    _run_main(monkeypatch, project, ["amussis", "status"], lambda _args: None)
    assert not (project / ".amussis").exists()


def test_funnel_never_writes_through_untrusted_state(
    tmp_path: Path, monkeypatch
) -> None:
    """A symlinked progression child is refused pre-handler; observability
    must not undo the refusal by appending through the link."""
    project = _project(tmp_path)
    outside = tmp_path / "outside.jsonl"
    outside.write_text("", encoding="utf-8")
    (project / ".amussis" / "progression.jsonl").symlink_to(outside)
    ran = []
    monkeypatch.setattr(
        cli_mod, "_resolve_handler", lambda _command: lambda _args: ran.append(True)
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert ran == []
    assert outside.read_text(encoding="utf-8") == ""


def test_subcommand_derivation_from_dests() -> None:
    assert cli_mod._attempt_subcommand(
        SimpleNamespace(plan_action="cluster", cluster_action="update")
    ) == "cluster/update"
    assert cli_mod._attempt_subcommand(
        SimpleNamespace(command="dev", dev_action="workflow")
    ) == "workflow"
    assert cli_mod._attempt_subcommand(SimpleNamespace(command="scan")) is None
    assert cli_mod._attempt_outcome(3) == "blocked_gate"
    assert cli_mod._attempt_outcome(130) == "interrupted"
    assert cli_mod._attempt_outcome(9) == "failure"


# --------------------------------------------------------------------------
# metrics pins
# --------------------------------------------------------------------------


def _crafted_events() -> list[dict]:
    base = "2026-01-01T00:00:"
    return [
        {"event_type": "command_attempt", "timestamp": f"{base}00+00:00",
         "command": "plan", "subcommand": "resolve",
         "outcome": "success", "exit_code": 0},
        {"event_type": "command_attempt", "timestamp": f"{base}10+00:00",
         "command": "plan", "subcommand": "resolve",
         "outcome": "blocked_gate", "exit_code": 3, "error_code": "triage_required"},
        {"event_type": "command_attempt", "timestamp": f"{base}30+00:00",
         "command": "plan", "subcommand": "resolve",
         "outcome": "blocked_gate", "exit_code": 3, "error_code": "triage_required"},
        {"event_type": "command_attempt", "timestamp": f"{base}40+00:00",
         "command": "plan", "subcommand": "resolve",
         "outcome": "usage_error", "exit_code": 2, "error_code": "usage"},
        {"event_type": "triage_complete", "timestamp": "2026-01-01T00:01:00+00:00"},
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:02:00+00:00",
         "command": "scan", "outcome": "success", "exit_code": 0},
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:02:30+00:00",
         "command": "scan", "outcome": "success", "exit_code": 0},
    ]


def _crafted_execution_log() -> list[dict]:
    return [
        {"timestamp": "2026-01-01T00:00:05+00:00", "action": "resolve"},
        {"timestamp": "2026-01-01T00:00:15+00:00", "action": "cluster_update"},
        {"timestamp": "2026-01-01T00:00:20+00:00", "action": "reorder"},
        {"timestamp": "2026-01-01T00:00:25+00:00", "action": "cluster_add"},
        {"timestamp": "2026-01-01T00:03:00+00:00", "action": "resolve"},
        {"timestamp": "2026-01-01T00:03:10+00:00", "action": "done"},
        {"timestamp": "2026-01-01T00:03:20+00:00", "action": "cluster_update"},
    ]


def test_metrics_retry_ratios_and_bookkeeping_on_crafted_history() -> None:
    metrics = dev_workflow_mod.compute_workflow_metrics(
        _crafted_events(), _crafted_execution_log()
    )

    assert len(metrics["cycles"]) == 2
    cycle1, cycle2 = metrics["cycles"]
    assert cycle1["complete"] is True
    assert cycle2["complete"] is False

    # Cycle 1: 4 attempts at plan:resolve, 1 completion -> retry ratio 4.0.
    assert cycle1["attempts_by_stage"] == {"plan:resolve": 4}
    assert cycle1["completions_by_stage"] == {"plan:resolve": 1}
    assert cycle1["retry_ratio_by_stage"] == {"plan:resolve": 4.0}
    assert cycle1["blocked_by_error_code"] == {"triage_required": 2}
    assert cycle1["blocked_by_stage_error_code"] == {
        "plan:resolve|triage_required": 2
    }
    assert cycle1["median_gap_seconds"] == 10.0
    assert cycle1["bookkeeping"]["productive"] == 1
    assert cycle1["bookkeeping"]["bookkeeping"] == 3
    assert cycle1["bookkeeping"]["ratio"] == 3.0

    # Cycle 2 (open): 2 scan attempts, 2 completions, gap 30s.
    assert cycle2["attempts_by_stage"] == {"scan": 2}
    assert cycle2["retry_ratio_by_stage"] == {"scan": 1.0}
    assert cycle2["median_gap_seconds"] == 30.0
    assert cycle2["bookkeeping"]["ratio"] == 0.5

    totals = metrics["totals"]
    assert totals["retry_ratio_by_stage"] == {"plan:resolve": 4.0, "scan": 1.0}
    assert totals["blocked_by_error_code"] == {"triage_required": 2}
    assert totals["median_gap_seconds"] == 20.0
    assert totals["bookkeeping"]["productive"] == 3
    assert totals["bookkeeping"]["bookkeeping"] == 4


def test_metrics_command_json_on_crafted_progression_file(
    tmp_path: Path, set_project_root, monkeypatch, capsys
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "progression.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in _crafted_events()),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        dev_workflow_mod,
        "load_plan",
        lambda: {"execution_log": _crafted_execution_log()},
    )

    cmd_dev(SimpleNamespace(dev_action="workflow", format="json", json=False))

    payload = json.loads(capsys.readouterr().out)
    assert payload["cycles"][0]["retry_ratio_by_stage"] == {"plan:resolve": 4.0}
    assert payload["cycles"][0]["blocked_by_error_code"] == {"triage_required": 2}
    assert payload["cycles"][0]["bookkeeping"]["ratio"] == 3.0
    assert payload["totals"]["attempts_by_stage"] == {
        "plan:resolve": 4,
        "scan": 2,
    }


def test_metrics_command_table_output(
    tmp_path: Path, set_project_root, monkeypatch, capsys
) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "progression.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in _crafted_events()),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        dev_workflow_mod,
        "load_plan",
        lambda: {"execution_log": _crafted_execution_log()},
    )

    cmd_dev(SimpleNamespace(dev_action="workflow", format="terminal", json=False))

    out = capsys.readouterr().out
    assert "Cycle 1 (complete)" in out
    assert "plan:resolve" in out
    assert "triage_required=2" in out


def test_metrics_command_empty_history(tmp_path: Path, set_project_root, capsys) -> None:
    cmd_dev(SimpleNamespace(dev_action="workflow", format="terminal", json=False))
    assert "No command_attempt events" in capsys.readouterr().out


def test_dev_workflow_parser_and_registry() -> None:
    parser = create_parser()
    args = parser.parse_args(["dev", "workflow"])
    assert args.command == "dev"
    assert args.dev_action == "workflow"
    assert args.format == "terminal"

    args = parser.parse_args(["dev", "workflow", "--format", "json"])
    assert args.format == "json"

    args = parser.parse_args(["dev", "workflow", "--json"])
    assert args.json is True


# --------------------------------------------------------------------------
# review-pinned hardening: dangling links, lock sidecar, quiet contention,
# positional command slot, untrusted tree on the parse path, boundary
# --------------------------------------------------------------------------


def test_recorder_never_follows_dangling_progression_symlink(tmp_path: Path) -> None:
    """A dangling link makes ``exists()`` False but ``is_symlink()`` True —
    following it would create the outside target file on first append."""
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    outside = tmp_path / "never-created.jsonl"
    (state_dir / "progression.jsonl").symlink_to(outside)
    record_command_attempt(
        command="status",
        subcommand=None,
        outcome="success",
        exit_code=0,
        state_dir=state_dir,
    )
    assert not outside.exists()


def test_recorder_never_follows_symlinked_lock_sidecar(tmp_path: Path) -> None:
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    outside = tmp_path / "outside.lock"
    outside.write_text("", encoding="utf-8")
    (state_dir / "progression.jsonl.lock").symlink_to(outside)
    record_command_attempt(
        command="status",
        subcommand=None,
        outcome="success",
        exit_code=0,
        state_dir=state_dir,
    )
    assert outside.read_text(encoding="utf-8") == ""
    assert not (state_dir / "progression.jsonl").exists()


def test_recorder_quiet_on_lock_contention(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """Lock acquisition failure still appends, but must not spray a WARNING
    onto stderr for a command whose contract is byte-identical output."""
    import logging

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()

    def _timeout(_fd):
        raise TimeoutError("lock contention")

    monkeypatch.setattr(progression_io, "_acquire_lock", _timeout)
    with caplog.at_level(logging.WARNING):
        record_command_attempt(
            command="status",
            subcommand=None,
            outcome="success",
            exit_code=0,
            state_dir=state_dir,
        )
    assert not [
        rec for rec in caplog.records
        if rec.levelno >= logging.WARNING and "progression lock" in rec.getMessage()
    ]
    events = [
        json.loads(line)
        for line in (state_dir / "progression.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert events and events[-1]["event_type"] == "command_attempt"


def test_parse_usage_error_ignores_phantom_command_tokens(
    tmp_path: Path, monkeypatch
) -> None:
    """A stray command-name token elsewhere in argv is not the invoked
    command; only the positional slot counts."""
    project = _project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "boguscmd", "status"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()
    assert excinfo.value.code == EXIT_USAGE
    assert _attempts(project) == []


def test_parse_usage_error_skips_global_option_values(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """A global option's value must not shadow the real positional slot."""
    project = _project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys, "argv", ["amussis", "--log-level", "debug", "scan", "--bogus"]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()
    assert excinfo.value.code == EXIT_USAGE
    attempts = [e for e in _attempts(project) if e["event_type"] == "command_attempt"]
    assert [a["command"] for a in attempts] == ["scan"]


def test_parse_usage_error_refuses_untrusted_state_tree(
    tmp_path: Path, monkeypatch
) -> None:
    """The parse path runs the same trust refusals as every write path: an
    escaping nested state entry refuses the whole tree, so no attempt is
    recorded (the recorder alone would append here — it only inspects the
    progression file and its lock sidecar)."""
    project = _project(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (project / ".amussis" / "state-rust.json").symlink_to(outside)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "status", "--bogus-flag"])
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()
    assert excinfo.value.code == EXIT_USAGE
    assert _attempts(project) == []
    assert outside.read_text(encoding="utf-8") == "{}"


def test_metrics_unplaceable_boundary_claims_no_entries() -> None:
    """A triage_complete with an unparseable timestamp has no upper bound:
    claiming entries would swallow the future and double-count them once
    the next window re-scans from the unchanged previous boundary."""
    events = [
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:00:10+00:00",
         "command": "plan", "subcommand": "resolve",
         "outcome": "success", "exit_code": 0},
        {"event_type": "triage_complete", "timestamp": "not-a-timestamp"},
        {"event_type": "command_attempt", "timestamp": "2026-01-01T00:01:00+00:00",
         "command": "scan", "outcome": "success", "exit_code": 0},
    ]
    execution = [
        {"timestamp": "2026-01-01T00:00:20+00:00", "action": "resolve"},
        {"timestamp": "2026-01-01T00:01:30+00:00", "action": "resolve"},
    ]
    metrics = dev_workflow_mod.compute_workflow_metrics(events, execution)
    cycle1, cycle2 = metrics["cycles"]
    assert cycle1["bookkeeping"]["productive"] == 0
    assert cycle2["bookkeeping"]["productive"] == 2
    assert metrics["totals"]["bookkeeping"]["productive"] == 2


# --------------------------------------------------------------------------
# plan resolve refusals leave progression untouched; successful runs and
# other commands retain their normal command_attempt telemetry.
# --------------------------------------------------------------------------


def _seed_progression_sentinels(project: Path) -> None:
    state_dir = project / ".amussis"
    state_dir.mkdir(exist_ok=True)
    (state_dir / "progression.jsonl").write_bytes(
        b'{"event_type":"sentinel"}\n'
    )
    (state_dir / "progression.jsonl.lock").write_bytes(b"sentinel-lock")


def _resolve_argv() -> list[str]:
    return [
        "amussis",
        "plan",
        "resolve",
        "unused::src/sample.py::x",
        "--note",
        "Verified the requested item against its recorded evidence.",
        "--attest",
        "I have actually reviewed this finding and I am not gaming the score.",
    ]


@pytest.mark.parametrize(
    ("failure", "expected_exit"),
    [
        (UsageError("bad invocation"), EXIT_USAGE),
        (PlanGateBlockedError("gate refused"), EXIT_BLOCKED),
        (SystemExit(EXIT_BLOCKED), EXIT_BLOCKED),
    ],
)
def test_refused_plan_resolve_leaves_existing_progression_untouched(
    tmp_path: Path,
    monkeypatch,
    failure: BaseException,
    expected_exit: int,
) -> None:
    project = _project(tmp_path)
    _seed_progression_sentinels(project)
    before = _project_snapshot(project)

    def handler(_args):
        raise failure

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", _resolve_argv())
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == expected_exit
    assert _project_snapshot(project) == before


def test_plan_resolve_unexpected_failure_leaves_progression_untouched(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    _seed_progression_sentinels(project)
    before = _project_snapshot(project)

    def handler(_args):
        raise RuntimeError("unexpected resolve failure")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", _resolve_argv())
    with pytest.raises(RuntimeError, match="unexpected resolve failure"):
        cli_mod.main()

    assert _project_snapshot(project) == before


def test_refused_plan_resolve_never_creates_state_dir(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path, state_dir=False)
    before = _project_snapshot(project)

    def handler(_args):
        raise UsageError("bad invocation")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", _resolve_argv())
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert _project_snapshot(project) == before
    assert not (project / ".amussis").exists()


def test_refused_plan_resolve_never_creates_progression(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    before = _project_snapshot(project)

    def handler(_args):
        raise UsageError("bad invocation")

    monkeypatch.setattr(cli_mod, "_resolve_handler", lambda _command: handler)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", _resolve_argv())
    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert _project_snapshot(project) == before
    assert not (project / ".amussis" / "progression.jsonl").exists()
    assert not (project / ".amussis" / "progression.jsonl.lock").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["amussis", "plan", "resolve", "--bogus"],
        ["amussis", "plan", "resolve"],
        ["amussis", "plan", "resolve", "unused::src/sample.py::x", "--bogus"],
        ["amussis", "--log-level", "debug", "plan", "resolve", "--bogus"],
        ["amussis", "--exclude", "resolve", "plan", "resolve", "--bogus"],
        ["amussis", "plan", "--lang", "python", "resolve", "--bogus"],
        ["amussis", "plan", "--log-level=debug", "resolve", "--bogus"],
        ["amussis", "plan", "--state", "resolve", "resolve", "--bogus"],
        ["amussis", "plan", "--state=resolve", "resolve", "--bogus"],
        ["amussis", "plan", "--output", "resolve", "resolve", "--bogus"],
    ],
)
def test_plan_resolve_parse_usage_errors_leave_progression_untouched(
    tmp_path: Path, monkeypatch, capsys, argv: list[str]
) -> None:
    project = _project(tmp_path)
    _seed_progression_sentinels(project)
    before = _project_snapshot(project)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert capsys.readouterr().err
    assert _project_snapshot(project) == before


def test_plan_resolve_parse_error_never_creates_state_dir(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path, state_dir=False)
    before = _project_snapshot(project)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "plan", "resolve", "--bogus"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert _project_snapshot(project) == before
    assert not (project / ".amussis").exists()


def test_plan_resolve_json_parse_error_emits_document_without_writes(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    project = _project(tmp_path)
    before = _project_snapshot(project)
    monkeypatch.chdir(project)
    monkeypatch.setattr(
        sys, "argv", ["amussis", "plan", "resolve", "--json", "--bogus"]
    )

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "usage"
    assert payload["error"]["exit_code"] == EXIT_USAGE
    assert _project_snapshot(project) == before


@pytest.mark.parametrize(
    "argv",
    [
        ["amussis", "plan", "--state", "resolve", "--bogus"],
        ["amussis", "plan", "--output", "resolve", "--bogus"],
        ["amussis", "plan", "--state=resolve", "--bogus"],
        ["amussis", "plan", "--output=resolve", "--bogus"],
    ],
)
def test_plan_option_values_named_resolve_are_not_plan_resolve_attempts(
    tmp_path: Path, monkeypatch, argv: list[str]
) -> None:
    project = _project(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    attempts = [
        event
        for event in _attempts(project)
        if event.get("event_type") == "command_attempt"
    ]
    assert len(attempts) == 1
    assert attempts[0]["command"] == "plan"
    assert "subcommand" not in attempts[0]
    assert attempts[0]["outcome"] == "usage_error"


def test_plan_resolve_parse_error_refuses_untrusted_state_tree(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (project / ".amussis" / "state-rust.json").symlink_to(outside)
    before = _project_snapshot(project)
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", ["amussis", "plan", "resolve", "--bogus"])

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_USAGE
    assert _attempts(project) == []
    assert _project_snapshot(project) == before
    assert outside.read_text(encoding="utf-8") == "{}"


def test_failed_plan_resolve_never_writes_through_untrusted_state(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    outside = tmp_path / "outside.jsonl"
    outside.write_text("", encoding="utf-8")
    (project / ".amussis" / "progression.jsonl").symlink_to(outside)
    ran: list[bool] = []
    monkeypatch.setattr(
        cli_mod,
        "_resolve_handler",
        lambda _command: lambda _args: ran.append(True),
    )
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "argv", _resolve_argv())

    with pytest.raises(SystemExit) as excinfo:
        cli_mod.main()

    assert excinfo.value.code == EXIT_BLOCKED
    assert ran == []
    assert outside.read_text(encoding="utf-8") == ""


def test_successful_plan_resolve_records_success_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    ran: list[bool] = []
    _run_main(
        monkeypatch,
        project,
        _resolve_argv(),
        lambda _args: ran.append(True),
    )

    assert ran == [True]
    attempts = [
        event
        for event in _attempts(project)
        if event.get("event_type") == "command_attempt"
    ]
    assert len(attempts) == 1
    assert attempts[0]["command"] == "plan"
    assert attempts[0]["subcommand"] == "resolve"
    assert attempts[0]["outcome"] == "success"
    assert attempts[0]["exit_code"] == 0
    assert "error_code" not in attempts[0]


def test_successful_plan_non_resolve_still_records_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    project = _project(tmp_path)
    _run_main(
        monkeypatch,
        project,
        ["amussis", "plan", "queue"],
        lambda _args: None,
    )

    attempts = [
        event
        for event in _attempts(project)
        if event.get("event_type") == "command_attempt"
    ]
    assert len(attempts) == 1
    assert attempts[0]["command"] == "plan"
    assert attempts[0]["subcommand"] == "queue"
    assert attempts[0]["outcome"] == "success"
    assert attempts[0]["exit_code"] == 0
